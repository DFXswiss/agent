# 08 Monitoring: device → VM → session

> As built: where the implementation refines or deviates from this document, see the register
> [`spec-deviations.md`](../spec-deviations.md#08-monitoring) (DOC-01).

Status: binding. Implements KONZEPT §7 (incl. the optional extensions, decided in ADR-018) and the resource part
of §6. Components: RUN (`agent_runner/metrics/`), GST (`/v1/metrics`), HUB (`agent_hub/monitoring/`), WEB
(monitoring screen), MON (`agent`: `deploy/monitoring/`). Conventions reused from the infrastructure repository
(file paths there: host Alloy agent `infrastructure/<host>/alloy-agent/config.alloy`, textfile scripts
`infrastructure/scripts/macos-memory-free.sh`, per-VM example `infrastructure/<vm-host>/bin/slot-vm-disk.sh`,
Grafana provisioning `infrastructure/<monitoring-hub>/monitoring-stack/grafana/provisioning/`, policies
`docs/policy/logging.md`, `docs/policy/host-baseline.md`).

## 1. Levels and metrics

Sampling interval 15 s (same as the existing scrape interval). All values historised (§4, §5).

| Metric (logical) | Device (physical Mac) | VM (Lima) | Session (sandbox unit) |
|---|---|---|---|
| CPU | `host_statistics` via `sysctl`/`top -l 1` parsing → used cores ratio | VZ process `%cpu` (`ps -o %cpu,rss,etime -p <pid>`) and guest `cpu_usage_usec` delta | cgroup `cpu.stat usage_usec` delta |
| RAM | `vm_stat` + `sysctl hw.memsize` → used/free/reclaimable bytes | inside the guest (MEMORY-HEALTH): `/proc/meminfo` `MemTotal`/`MemAvailable` (`mem_used` = their difference), PSI `/proc/pressure/memory` (`some`/`full` avg10, stall time), `/proc/vmstat oom_kill`; the host's VZ physical footprint (`ps rss`; high-water mark) + hostagent RSS in the textfile and, as what the VM holds on the device, in the sample's `host_mem_bytes` (DEVICE-LOAD) | cgroup `memory.current`, `memory.max`, `memory.events oom_kill` |
| Disk | `df -k` of the volume holding `$LIMA_HOME` | allocated blocks of `<instance>/disk` (`stat`, `du -k`), guest filesystem used/total | workspace bytes (scanner), cgroup `io.stat` read/write bytes |
| Network | `netstat -ib` counters of active interfaces | `nettop -P -L 1 -p <hostagent pid>` bytes (usernet runs in hostagent), guest `/proc/net/dev` | cgroup socket counters are not available: per-session model traffic bytes from the gateway (`usage` records: request/response bytes) |
| Runtime | `sysctl kern.boottime` | VZ process `etime`, guest `uptime` | session `created_at`/state durations |
| Reachability | hub presence (heartbeat) | `GET /v1/health` over the control socket (`probe_ok`) | unit active + last hook/journal activity |
| State | runner state, sync state | VM state (`02-data-model.md` §2.4) | session state (§2.4.1) |
| Free capacity | memory really free for VMs, pool ready (no VM slots, ADR-364) | – | – |

**Memory health of every VM (MEMORY-HEALTH; decision of the client 2026-12-01: "das muss zwingend gemessen und
protokolliert werden").** The host's figure of a VM says what the VM costs the device, not what runs in it: a
Virtualization.framework guest never gives memory back, so a VM that ran for a while shows about its full size (32-GiB
work VMs used 3-7 GiB inside), and the VZ process' RSS can even exceed the VM's size (14.4 GB for an 8-GiB VM: the
process' own memory beside the guest RAM). The runner therefore measures every VM it manages inside the guest, every
round (15 s): workgroup VMs (`runner.vm`, the pool included) through the guest's `GET /v1/metrics` (fields
`mem_available_bytes`, `mem_psi_*`, `oom_kills_total` of `vm_metrics`), work VMs (`runner.workvm`) with one `tail -n
+1` of `/proc/meminfo`, `/proc/pressure/memory`, `/proc/vmstat`, `/proc/stat`, `/proc/pressure/cpu` and `/proc/loadavg`
over their control channel (the shell of the job helper; no agent in the VM, ADR-059 addendum 7; the `==> file <==`
headers keep the two PSI files apart), bounded by 5 s and concurrent for all VMs. Each VM sample carries
`mem_total_bytes`, `mem_available_bytes`, `mem_used_bytes` (= MemTotal - MemAvailable, so never above what the VM
holds), `mem_psi_some_avg10`, `mem_psi_full_avg10` (ratios), `mem_psi_some_total_usec`, `mem_psi_full_total_usec`
(counters), `oom_kills_total` (counter; a restart of the VM resets it, read like the other counters) and `mem_probe`:
`ok`, or `unavailable` when the VM did not answer in time or sent no memory health - then every memory value is null,
never 0 and never an older value (`agent_runner/metrics/memory.py`). A workgroup VM whose guest is older than this
(0.31.0 and before) sends only its MemTotal and its used memory (MemTotal - MemAvailable, measured inside it): its
MemAvailable is their difference and its pressure and OOM kills are null until the VM is rebuilt.

**CPU health of every VM (CPU-HEALTH).** The same probe, with the same rules, gives the CPU inside the guest
(`agent_runner/metrics/cpu.py`): `cpu_busy_ratio` (the busy share of the guest's vCPUs between this and the previous
answer: the busy time of `/proc/stat` - user, nice, system, irq, softirq, steal - over the time of all CPUs including
idle and iowait, so neither clock is trusted; null for the first answer of a VM and after its counters fell, never 0),
`cpu_psi_some_avg10` (ratio) and `cpu_psi_some_total_usec` (counter) of `/proc/pressure/cpu`, `load1` and `vcpus` (the
`cpu<N>` lines of `/proc/stat`), and `cpu_probe` (`ok`, or `unavailable` with every CPU value null). The guest's
`GET /v1/metrics` carries `cpu_count`, `cpu_total_usec`, `cpu_psi_some_avg10` and `cpu_psi_some_total_usec` for it
(optional fields; `guest/objects.json#/$defs/vm_metrics`).

**Device load (DEVICE-LOAD).** For the admin page "Device load" of the web, every device sample also carries
`device_load` (`agent_runner/metrics/load.py`): one `ps -A -o pid=,user=,rss=,%cpu=,comm=` and `vm_stat` per round split
the device's physical RAM into kernel (`wired`), work VMs (the warm pool's included: they hold RAM without a session,
so they have no sample of their own), workgroup VMs (the VZ processes of their disks), Lima helpers
(`limactl`), runner software (the runner's and the slot accounts' other processes), macOS services, unassigned (the
rest: compressor, shared and purgeable pages), file cache (file-backed pages, reclaimable) and free, and its cores into
the same categories plus unassigned and free (`top`'s use). Resident sizes count shared pages per process, so the split
is a close estimate. Without `ps`, `vm_stat` or `top`'s use the round carries `device_load` null, never zeros. A VM
sample carries what the VM holds on the device: `host_mem_bytes` (VZ RSS, plus the hostagent for a workgroup VM) and
`host_cpu_ratio` (VZ `%cpu` / 100); a work VM of a slot account, whose processes the runner cannot look up by its disk,
takes them from the VZ process of its slot account (`<prefix>wvmNN`). These values are read
from the newest raw sample only (no series, no rollup).

VZ process lookup: `lsof -t <lima instance dir>/disk` (same user, no sudo), excluding the hostagent PID
(Spike A `vm-metrics.sh`). Command parsing is stdlib `subprocess` with fixed argv, 5 s timeout; a failing probe
yields `probe_ok 0` for that target, never an exception that stops sampling.

## 2. Sampling pipeline (runner)

1. Every 15 s the `metrics` task collects device values, `limactl list --json`, VZ/hostagent process values per
   VM, and `GET /v1/metrics` from every running guest (timeout 2 s).
2. Builds one sample per entity (`02-data-model.md` §2.8 columns) and
3. writes **sink A** (textfile, §3) and **sink B** (hub outbox item `metrics`, §4).
Sampling runs independently of the hub connection; outbox items queue during outages (bounded: samples older
than 48 h are dropped before push, counted in `agent_runner_device_metrics_dropped_total`).

## 3. Sink A – Prometheus via the existing stack

- File `<TEXTFILE_DIR>/agent_runner.prom`, written atomically like the infrastructure scripts: temp file
  `.agent_runner.prom.XXXXXX` (not ending in `.prom`) in the same directory, one write of the complete body,
  `chmod 0644`, `rename`. `TEXTFILE_DIR` is the directory of the host's `node_exporter.args`
  (`--collector.textfile.directory=…`). The runner user needs write access to that directory (installation
  step documented in the prepared infrastructure patch).
- Scraped by the existing host node_exporter and pushed by the existing host Alloy agent, which adds
  `server="<host>"`. **No new ports, no exporter process, no Prometheus or Alloy inside VMs, no push password in
  any VM** (the VM boundary of `00-overview.md` B4 stays intact).
- Every metric has `# HELP` and `# TYPE`. Labels carry IDs only (`vm` = `vm-<8 hex>`, `session` = session UUID,
  `wg` = workgroup UUID, `state`) – no names, e-mails or other personal data (`docs/policy/logging.md` §2).
  Cardinality: session series exist only while the session is not `stopped` plus 15 min; at ≤ 56 VMs × a few
  sessions per VM and 15-day retention this stays in the low thousands of series per device.

| Metric | Type | Labels |
|---|---|---|
| `agent_runner_textfile_timestamp_seconds` | gauge | – |
| `agent_runner_device_up` / `agent_runner_device_hub_connected` / `agent_runner_device_sync_fatal` | gauge | – |
| `agent_runner_device_outbox_backlog` | gauge | – |
| `agent_runner_device_outbox_held` / `agent_runner_device_outbox_held_scopes` (items and scopes waiting in the scope queues of the outbox, outside the backlog; KOR-08, KOR-10) | gauge | – |
| `agent_runner_device_vm_slots_total` / `_free` / `agent_runner_device_vm_memory_budget_bytes` / `_used_bytes` / `agent_runner_device_pool_ready` | gauge | – |
| `agent_runner_device_capacity_low` | gauge (1 when the host is really short: under 10 % of the RAM above the reserve really free, or the CPU over its bound; ADR-364) | – |
| `agent_runner_store_connections` (the daemon's store connections: `in_use`, `idle`; HOT-40, 05-runner.md §1.3 `STORE_CONNECTIONS`) / `agent_runner_store_connections_max` / `agent_runner_store_connection_requests_waiting` (requests waiting for a connection; above 0 for long is the bottleneck, `runner doctor` check `store_connections`) | gauge | `pool` (`agent-runner`, `agent-runner-read`: the read lane), `state` |
| `agent_runner_store_connection_timeouts_total` (requests that got no store connection in time, `PoolTimeout`; alert `agent-runner-store-pool-timeouts`, HOT-42) | counter | `pool` |
| `agent_runner_device_session_starts` (session starts and resumes `running`, or `waiting` for their turn while a transitional brake holds them - by default none waits; HOT-42, 05-runner.md §6.1) / `agent_runner_device_session_start_wait_seconds_max` (how long the oldest start or resume that still waits has waited, 0 without one) | gauge | `state` / – |
| `agent_runner_github_requests_total` (GitHub requests by type of work - the operation type, `keeper`, `other` -, endpoint - method and path with names, numbers and SHAs replaced - and outcome: `counted`, `not_modified` (a `304` GitHub does not count), `cached` (no request); HOT-52, ADR-370) / `agent_runner_github_session_requests_total` (counted requests per session) | counter | `type`, `endpoint`, `outcome` / `session` |
| `agent_runner_github_rate_limit` / `agent_runner_github_rate_remaining` / `agent_runner_github_rate_reset_timestamp_seconds` (a GitHub account's quota as its last answer named it; HOT-52, ADR-370) | gauge | `account` (`account:<GitHub account ID>`), `resource` (`core`, `graphql`, ...) |
| `agent_runner_device_vms_broken` | gauge (workgroup VMs set aside after a failed restart, kept for the analysis; HOT-34, `05-runner.md` §3.3) | – |
| `agent_runner_workvm_slots` (work VM slots: `held` by a work VM that is not stopped or a pool entry, `free`; only on a device with work VMs; ADR-059 addendum 4, 05-runner.md §3.7) | gauge | `state` |
| `agent_runner_workvm_requests_waiting` (requests waiting for a work VM slot) / `agent_runner_workvm_stopped` (stopped work VMs: disk kept, no slot held) | gauge | – |
| `agent_runner_workvm_memory_free_bytes` (RAM a new work VM may use: above the host's base need - 4 GiB, or `MEMORY_RESERVE_MIB` -, less what workgroup VMs - also those starting - and work VMs hold, each with its host share of 208 MiB (05 §1.3.1); the device admission, 05 §3.8) / `agent_runner_workvm_cpu_load_ratio` (host CPU load per core; new VMs only while about 1–2 cores stay free, or up to `CPU_LOAD_MAX_PERCENT`) / `agent_runner_workvm_disk_used_bytes` (disk of work VMs and their pool, bounded by `WORKVM_DISK_QUOTA_GIB`) | gauge | – |
| `agent_runner_admission_active` / `agent_runner_admission_waiting` (the device's admission, 05-runner.md §3.8: active instances and waiting requests per kind - `session`, `work`, `ci`; the kind with the fewest active goes first; on a device with work VMs) | gauge | `kind` |
| `agent_runner_workvm_unresponsive` (running work VMs whose control channel has not answered for 2 minutes - the alarm of HOT-45, 13-work-vm.md §7; alert when above 0; on a device with work VMs) | gauge | – |
| `agent_runner_workvm_boundary_ok` (1 while the network boundary of the work VMs holds - the watcher runs with a fresh state and the loaded anchor matches -, 0 otherwise; HOT-57, 13-work-vm.md §6.4; alert `agent-runner-workvm-boundary` when 0; on a device with work VMs) | gauge | – |
| `agent_runner_device_verify_failures_total`, `agent_runner_device_metrics_dropped_total`, `agent_runner_vm_start_failures_total` | counter | – |
| `agent_runner_device_start_timeouts_total` (session starts that timed out, `agent_start_timeout`: no progress of the agent or too long; the runner sets a main session's start up again on another VM; HOT-42) | counter | – |
| `agent_runner_device_outbox_rejected_total` (outbox items the hub acknowledged as `rejected`; the log line `runner.sync item_rejected` names kind and code, for a session transition also the hub's and the reported state; HOT-44, `05-runner.md` §2.3) | counter | – |
| `agent_runner_vm_placements_total` (session placements on workgroup VMs, HOT-32, 05-runner.md §3.3: `preferred`, `room` - room measured on a running VM -, `restart`, `replaced`, `new_vm`, `moved` - a full preferred VM left, HOT-48 -, `refused`) | counter | `reason` |
| `agent_runner_vm_room_checks_total` (room checks of a VM before a placement, 05-runner.md §3.3.1: `room`, `full` - measured -, `unmeasured` - its guest did not answer in 2 s, no room -, `size` - an older size, takes no new session -, `golden` - an older golden while a newer one is ready, takes no new task; a running one still does when no VM of the newest golden can be made) | counter | `result` |
| `agent_runner_operator_github_connects_total`, `agent_runner_operator_github_connect_failures_total` (connects through the operator's GitHub token; KOR-27, ADR-053) | counter | – |
| `agent_runner_device_reads_slow_total` (platform calls of sessions - reads, work VM and browser calls, operation requests, relays - taken by the runner or answered more than 30 s after the session made them; log line `runner.alert read_slow`, audit `runner.alert` once per session in 10 min, Grafana rule `agent-runner-reads-slow`; HOT-46) | counter | – |
| `agent_runner_workvm_starts_total`, `agent_runner_workvm_cold_starts_total` (work VMs started, and of those cloned on demand instead of taken from the warm pool), `agent_runner_workvm_start_queue_seconds_total` / `_clone_seconds_total` / `_boot_seconds_total` / `_ready_seconds_total` (summed seconds of each phase of those starts: capacity queue, clone, boot, ready check; the `rate` of a phase over the `rate` of the starts is its mean; log line `runner.workvm start_phases` per start; `13-work-vm.md` §7), `agent_runner_workvm_start_failures_total` (work VM starts that failed in Lima or the ready check: new, stopped and pool VMs; HOT-42) | counter | – |
| `agent_runner_device_model_spend_usd` (platform key, daily) | gauge | `window` |
| `agent_runner_operator_subscription_files` (token files of the operator's subscriptions by state `usable`, `exhausted`, `blocked`, `deferred`, `ignored`; only while `OPERATOR_SUBSCRIPTION_DIR` is set; ADR-052, `exhausted` ADR-081). Token files only: the further subscriptions the pool uses (`sub-<record ID>`, ADR-090 §3) are not counted here, nor by `doctor` `operator_subscriptions` or the snapshot `operator_quota`; this is a device figure, never the count of the subscriptions (that is the provider line of "My subscriptions", ADR-091 §3b) | gauge | `state` |
| `agent_runner_operator_subscription_sessions` (sessions bound to a token file) | gauge | `file` (file name without `.token`, chosen by the operator) |
| `agent_runner_operator_subscription_newest_change_age_seconds` (since the newest change of a token file) | gauge | – |
| `agent_runner_subscription_unmeasurable_seconds` (since a subscription this device measures could last not be measured; only while it cannot, 05-runner.md section 10.6a) | gauge | `subscription` (record ID), `cause`, `blocker` (`none` while the platform logs it in itself) |
| `agent_runner_vm_probe_ok` | gauge | `vm`, `wg` |
| `agent_runner_vm_state` | gauge (1 for the current state) | `vm`, `wg`, `state` |
| `agent_runner_vm_cpu_ratio`, `agent_runner_vm_memory_bytes`, `agent_runner_vm_memory_limit_bytes`, `agent_runner_vm_disk_used_bytes`, `agent_runner_vm_disk_limit_bytes`, `agent_runner_vm_uptime_seconds` | gauge | `vm`, `wg` |
| `agent_runner_vm_network_receive_bytes_total` / `_transmit_bytes_total` | counter | `vm`, `wg` |
| `agent_runner_vm_sessions` | gauge | `vm`, `wg`, `state` |
| `agent_runner_vm_guest_service_memory_bytes`, `agent_runner_vm_guest_service_threads` (resident memory and threads of `agent-guest-control` and `agent-guest-api` inside the VM, guest `GET /v1/metrics` `services`; HOT-55) | gauge | `vm`, `wg`, `service` (`control`, `api`) |
| `agent_runner_session_cpu_ratio`, `agent_runner_session_memory_bytes`, `agent_runner_session_memory_limit_bytes`, `agent_runner_session_workspace_bytes`, `agent_runner_session_runtime_seconds` | gauge | `vm`, `session` |
| `agent_runner_session_io_read_bytes_total` / `_write_bytes_total`, `agent_runner_session_oom_kills_total`, `agent_runner_session_hook_denies_total`, `agent_runner_session_hook_errors_total`, `agent_runner_session_sandbox_denials_total`, `agent_runner_session_egress_denied_total`, `agent_runner_session_model_tokens_total` (`direction`) | counter | `vm`, `session` |

Device-level host metrics (CPU, RAM, disk, network, boot time) are **not** duplicated: they come from the
existing node_exporter + `macos-memory-free.sh` series under the same `server` label.

## 4. Sink B – hub (web display and user-owned devices)

- Outbox item `metrics` (`03-api.md` §6.1) with samples of the device, its VMs and sessions → `metric_sample`
  (raw, 7 h since HOT-37) → 5-minute `metric_rollup` (avg/max, 90 days) built by a hub background task every 5 min.
- Works for user-owned devices that have no DFX monitoring stack.
- Usage, cost, context and quota values are not resource metrics; they arrive as `usage`/`quota` items
  (`usage_counter`, `quota_snapshot`).

### 4.1 Memory timeline of every job (MEMORY-HEALTH)

Every job that runs in a work VM - a `test.run` (`runner.test_run`), a command of `workvm_exec`, a CI check - runs
through the job helper `workvm-job` in its own cgroup (the transient unit `workvm-job-<id>.service`). Its supervisor
samples, from the start of the command to its end, every `MEMORY_INTERVAL` = 5 s: the job's own memory
(`memory.current` of that cgroup), the VM's `MemAvailable`, the memory pressure (PSI `some`/`full` avg10) and the job's
CPU time so far (`cpu.stat usage_usec` of that cgroup, CPU-HEALTH: two points give the cores the job used between
them). 5 s
shows the steps of a test run (a worker that starts, a build step that links) while one sample - four small files -
costs the job nothing measurable; peaks between two samples are kept by the cgroup's `memory.peak`. The supervisor runs in
the job's unit, so the job's bytes include its own few MiB (Python and the sampler thread). A slot the sampler
could not take in time (the VM too busy to wake it) is written as missing, never filled in; at the exit it writes a
last point and the cgroup's `memory.peak` and `memory.events oom_kill` (a job the OOM killer hit shows a count above 0).
A timeline longer than 6 hours is folded to at most 4320 points (two neighbours into the larger job bytes, the smaller
available bytes, the larger pressure and the later CPU time; a pair with a missed point stays missed; the step
doubles), so it still covers the whole runtime.

The runner reads the finished timeline once, after the job ended and before its VM goes (`workvm-job memory <id>`,
`agent_runner/workvm/jobmemory.py`, never while the job runs), and sends it as the outbox item `job_memory`; the hub
keeps it in `job_memory` for 90 days like the rollups. A job of an older work image has no timeline (logged as
`runner.workvm job_memory_missing`), and so has a job whose work VM's alarm is raised (`reason=unresponsive`: its
teardown does not ask it, HOT-45). Read it with `GET /v1/monitoring/job?id=<tr-…|j-…>` (03-api.md §4.11),
`agent-platform test show <tr-…|j-…>` (its `memory`, with a summary) and in the web on the card of an ended test run
and of an ended work VM job (`workvm.run`), with charts of the job's memory, the VM's memory pressure and the job's
CPU. A CI check's job (`j-…`) is named by its audit row `ci.job` (stage `ended`, detail `job_id`), whose row in the
web's audit view opens the same timeline; `agent-platform test show <j-…> --task <task>` gives it with `job` null (a
CI job has no `workvm.run` event). The runner's window of a test run's or CI check's job is the job's own start (when
the helper started it, not when the run was requested) and its end, taken before the log capture; the timeline's
times are the VM's own when they lie within that window (60 s slack). A timeline reaches the hub a few seconds after
the job's end: the web reads a missing one again ("Reload", or when it is opened again).

### 4.2 The VM start queue of a device (VM-QUEUE)

- Every device sample carries the device's VM start queue (`vm_queue`, `05-runner.md` §3.8): the waiting starts per
  kind (`session`, `work`, `ci`) and the oldest 100 with kind, task ID, requested RAM and vCPUs, since when and the
  reason of the last refusal by the admission (`cpu`, `memory`, `disk`, `macos`, `turn`, or none while nothing the
  admission judges holds it back), and whether it is a refused session's hold (the hub places its next attempt, here
  or on another device, unless the session was placed here meanwhile). No name, no title, no text.
- The hub keeps the newest queue of each device (`device_vm_queue`, `02-data-model.md` §2.8; an older sample never
  replaces it) and reads it with its time and `stale` like every sample (`agent_hub.monitoring.vm_queue`). A device that
  never reported one has no queue: the display says "not available", never "nobody waiting".
- The display: the table "Queue" per device for platform admins (one row per kind: number waiting, enqueued from - to,
  longest wait; the entries on a click: task, size, reason, since), part of the platform overview of devices and VMs;
  the web component is `web/src/ui/vm-queue/VmQueue.tsx`.
- Rollout: hub first (migration 0064, then the code): an older hub refuses a `metrics` item whose device sample carries
  `vm_queue` (`request_invalid`).

## 5. Grafana assets (`agent`: `deploy/monitoring/`)

Delivered as a **prepared patch** for the infrastructure repository (created under `deploy/monitoring/patch/`,
never pushed there; `PROJECT.md`):

| Asset | Target path in the infrastructure repo | Content |
|---|---|---|
| `dashboards/agent-platform-devices.json` | `grafana/provisioning/dashboards/json/Agent platform/` | per `server`: slots total/free, pool, VM memory budget, VMs by state, outbox backlog, hub connected, sync fatal; uid `agent-platform-devices` |
| `dashboards/agent-platform-vms.json` | same folder | variable `vm` from `label_values(agent_runner_vm_state, vm)`; CPU, memory vs limit, disk, network, uptime, sessions by state, probe |
| `dashboards/agent-platform-sessions.json` | same folder | variable `session`; CPU, memory vs limit, workspace, IO, OOM, hook denies, egress denies, model tokens |
| `alerting/agent-platform.yaml` | `grafana/provisioning/alerting/` | rules below; format `apiVersion: 1`, folder `Infrastructure`, interval 1m, `execErrState: OK`, `noDataState: OK`, header comment explaining each rule |
| `textfile-dir.md` + install step | host README / install script | runner user write access to the textfile directory |
| inventory tile | `dashboard-inventory.toml` | `[[servers]]` tile for the runner device (`prom_server`, `prom_instance = "localhost:9100"`) if not present |
| absence alert | `fleet-host-memory-absent` selector + own zero fallback | for a new runner device |

Alert rules (all `severity` + `component="agent-platform"`):

| Rule | Expression (sketch) | For |
|---|---|---|
| `agent-runner-textfile-absent` | `count_over_time(agent_runner_textfile_timestamp_seconds{server=…}[10m]) < 20 or label_replace(vector(0),…)` (pushed metrics go stale, `up` is useless – existing guest-memory pattern) | 10m |
| `agent-runner-textfile-stale` | `time() - agent_runner_textfile_timestamp_seconds > 120` | 5m |
| `agent-runner-capacity-low` (bottleneck warning) | `agent_runner_device_capacity_low == 1` | 10m |
| `agent-runner-vm-probe-failed` | `max by (server, vm)(agent_runner_vm_probe_ok) == 0` | 5m |
| `agent-runner-session-oom` | `increase(agent_runner_session_oom_kills_total[15m]) > 0` | 0m |
| `agent-runner-sync-fatal` | `agent_runner_device_sync_fatal == 1` | 0m |
| `agent-runner-hub-disconnected` | `agent_runner_device_hub_connected == 0` | 10m |
| `agent-runner-vm-broken` (critical) | `agent_runner_device_vms_broken > 0` (log line `runner.alert vm_broken` names the VM) | 0m |
| `agent-hub-database-per-task` (HOT-37, ADR-111 §4) | `max by (server) (agent_hub_database_bytes_per_active_task) > 50 MiB` - the hub's own textfile `agent_hub.prom` (`AGENT_HUB_TEXTFILE_DIR`, `agent_hub.storage.textfile`) | 30m |
| `agent-runner-reads-slow` (critical, HOT-46) | `sum by (server)(increase(agent_runner_device_reads_slow_total[5m])) > 0` (log line `runner.alert read_slow` names the session, the kind and the stage) | 0m |
| `agent-runner-store-pool-timeouts` (HOT-42) | `sum by (server)(increase(agent_runner_store_connection_timeouts_total[10m])) > 0` | 0m |
| `agent-runner-vm-start-failed` (HOT-42) | `sum by (server)(increase(agent_runner_vm_start_failures_total[15m])) + sum by (server)(increase(agent_runner_workvm_start_failures_total[15m])) > 0` (the runner log names the reason) | 0m |
| `agent-runner-agent-start-timeout` (HOT-42) | `sum by (server)(increase(agent_runner_device_start_timeouts_total[15m])) > 0` (log line `runner.session agent_start_timeout` names the session) | 0m |
| `agent-runner-outbox-rejected` | `increase(agent_runner_device_outbox_rejected_total[15m]) > 0` (log lines `runner.sync item_rejected` and `runner.alert session_transition_rejected` / `outbox_item_rejected` name kind, code and states; HOT-44) | 0m |
| `agent-runner-subscription-unmeasurable` | `agent_runner_subscription_unmeasurable_seconds > 1800` (warning; the gauge is an age) | 0m |
| `agent-runner-workvm-boundary` (critical, HOT-57) | `max by (server) (1 - agent_runner_workvm_boundary_ok) > 0` (the watcher of the work VMs' boundary does not run or the anchor does not match; log line `runner.alert workvm_boundary` names the problems) | 0m |
| `agent-runner-guest-memory-high` (HOT-55) | `sum by (server, vm)(agent_runner_vm_guest_service_memory_bytes) > 300 MB` (a fresh VM: about 50 MB; restart: `runbooks/guest-services-restart.md`) | 15m |
| `agent-runner-guest-memory-growing` (HOT-55) | `min_over_time(sum by (server, vm)(…)[1h:1m]) - min_over_time(sum by (server, vm)(…)[1h:1m] offset 2h) > 100 MB` (the floor of the last hour rose; short peaks do not count) | 30m |

Every line of the runner log (`runner.err.log`) starts with its time, `ts=<RFC 3339 UTC with milliseconds>`, as its
first `key=value` field (HOT-42, `agent_runner.logstamp`), so a fact line can be placed in time and parsed.

Runner alerts outside the textfile: `runner.alert <name>` log lines - among them `vm_placed_full` (a session placed on
a preferred VM without room because something live ties it there or its move found no VM, with the reason `stay=`;
05-runner.md §3.3.1, HOT-48) -, some also outbox audit rows
`runner.alert {alert,value}` at the hub: `origin_seq_conflict` (also `agent_runner_device_sync_fatal`),
`outbox_items_lost` (audit; items lost after a hub restore below the runner's 1 h outbox retention, `05-runner.md`
§2.3, KOR-10), `outbox_conflict_recovered` (audit; items the store lost in a power cut while the hub had them, the
runner took the hub's position, `05-runner.md` §2.3, HOT-25), `outbox_discarded` (audit; ADR-047) and
`task_failing name=<task> restarts=<n>` / `task_recovered name=<task>` (log line only; a daemon task failed more than
10 times in 60 s of its run time and stays in its restart while the daemon goes on, `05-runner.md` §1.1, HOT-59),
`pass_failing area=<workvm|vm> pass=<name> error=<type> [errno=<name>] at=<place>` / `pass_recovered` (log line only;
once per failing pass of the work VM and VM tasks, also for a failure of the whole device such as `errno=EMFILE`;
the pass catches it and goes on, so `task_failing` never sees it; HOT-59) and
`loop_stalled seconds=<s> at=<frames>` (log line only; the daemon's event loop did not run for more than one second,
once per stall, with the frames that blocked it; `05-runner.md` §1, task `loop-watch`, HOT-49), `open_files_high
open=<n> limit=<n> percent=<p>` (log line only; the daemon's open descriptors passed 70 % of its limit, task
`files-watch`), `open_files_exhausted task=<name> errno=EMFILE|ENFILE reason=<text> open=<n|unknown> limit=<n>` (a
daemon task failed for want of descriptors), `open_files_limit_low limit=<n> need=<n>` (the start could not raise
the limit to the need; all three `05-runner.md` §1.1, HOT-61) and `memory_growing rss_bytes=<peak>
grown_bytes=<growth> seconds=<s>` (log line only; the daemon's own peak resident memory grew by 256 MiB or more within
30 s, read by the thread of `loop-watch` with `getrusage`, without a `fork`, once per episode; `runner.memory settled`
ends it; the peak only rises, so growth below an earlier peak is not seen; no other figure of the monitoring measures
the runner process itself; HOT-63). No alert rule watches them yet; they are read in the audit log
and the runner log.

## 6. Display in agent.dfx.swiss

| Viewer | Device level | VM level | Session level |
|---|---|---|---|
| Org member | devices of the org and platform devices assigned to the org's workgroups: online, CPU, RAM, disk, free capacity, `capacity_low` badge | VMs of workgroups with `wg:read` | sessions of workgroups with `wg:read` incl. usage/cost/context |
| Org admin | same | same | same + audit links |
| Task reader | – | – | sessions of the task (task screen) |
| Quota owner | – | – | own subscription quotas (`GET /v1/me/quotas`) |

A platform device is shared between orgs: other orgs' VMs and sessions are never shown, only device totals.
API: `GET /v1/monitoring/overview`, `GET /v1/monitoring/series` (`03-api.md` §4.11), SSE `metrics` frames while the
monitoring screen is open. Ranges offered: 15 min, 1 h, 6 h, 24 h (raw), 7 d, 30 d, 90 d (rollups). Values shown
with units; stale data (> 60 s) is greyed with the age. Smartphone: one column, sparklines (`06-web.md`).

Memory alerts (MEMORY-HEALTH): the overview gives every VM and work VM `memory_alerts`, which the monitoring screen
shows as a badge on its row: `available_low` - MemAvailable below 10 % of MemTotal (`AVAILABLE_LOW_RATIO`),
`pressure` - PSI some avg10 above 1 % (`PRESSURE_SOME_RATIO`), `oom_kill` - a new OOM kill within the last 15 minutes
(`OOM_WINDOW`, a counter that fell after a restart counts its new value); thresholds in
`agent_hub/monitoring/read.py`. The VM's charts include the memory health series.

Status of a VM (CPU-HEALTH, DEVICE-LOAD): the overview gives every VM and work VM `status` = `{memory, cpu}`, each
`ok`, `tight` or `at_limit` from its newest fresh measured sample, null without one and null when the level's main
figure - MemAvailable of MemTotal, the busy share (null for a VM's first sample) - was not measured, unless the
pressure or an alert alone shows `tight` or `at_limit` ("enough reserve" is never said of an unmeasured value;
`vm_status`, constants in `agent_hub/monitoring/read.py`): memory `at_limit` with a memory alert (also when the fresh sample could not measure
the memory: an OOM kill within the window stays a fact), `tight` with MemAvailable below 25 %
(`MEMORY_TIGHT_RATIO`) or PSI some above 0.1 % (`MEMORY_TIGHT_PRESSURE`); CPU `at_limit` above 90 % busy
(`CPU_SATURATED_BUSY`) or PSI cpu some above 20 % (`CPU_SATURATED_PRESSURE`), `tight` above 70 % (`CPU_TIGHT_BUSY`) or
5 % (`CPU_TIGHT_PRESSURE`); a work VM's busy share counts against the vCPUs its jobs may use (the job slice keeps
`WORKVM_RESERVED_VCPUS` = 1 for the guest, #374: busy × vCPUs / (vCPUs − 1), at most 100 %, `job_busy`), so a job
that uses all it may is `at_limit`; a work VM's status names that figure (`job_busy_ratio`), which the web shows
beside the busy share of all vCPUs. The live `metrics` frames carry the `status` and `memory_alerts` of each VM's
and work VM's sample, so a badge always belongs to the values shown beside it; a row whose sample has turned stale
since shows no badge, alert or job-limit share (a judgement of then is no state of now). The VM's charts include the CPU health
series.

Device load (DEVICE-LOAD): the web's admin page "Device load" (only for org admins; `device_load` itself holds device
totals per category, no VM, session or org, and reaches the members like the device's other totals) shows, per platform device of the
overview, a switch RAM | CPU above one stacked bar of the device's RAM (or cores) and the list of its categories
(`device_load`, §1) with GB (cores) and percent; work VMs and workgroup VMs open on click into one row per VM: what it
holds on the device (`host_mem_bytes`, `host_cpu_ratio`), what it was given (`mem_limit_bytes`, `vcpus`) and its
status badge with the in-VM values (available GB and %, OOM kills; busy %, CPU pressure, load), for a work VM its task
and its running job, for a workgroup VM the tasks of its sessions. Every value comes from the stored samples with its
measurement time; a VM without a fresh sample shows "unavailable". A footnote says that a VM keeps the host RAM it once
used and that the in-VM status shows the real headroom.

### 6.1 UI health of the web clients (early warning, ADR-086 §5, KOR-35)

The web client observes long tasks of its main thread (`PerformanceObserver('longtask')`, else event-loop gaps of a
1 s timer) and counts, per **view type** – a closed list of route patterns and tabs in
`contracts/enums/ui-views.json` (e.g. `task.chat`, `monitoring`), never an ID – the blocks over 200 ms (`count`),
their summed duration (`blocked_ms`) and the bucket of the longest one (`max_bucket`: 200, 500, 1 000, 2 000,
5 000, 10 000, 30 000 ms). At most once an hour, and only when it counted something, it sends
`POST /v1/telemetry/ui {version, views}` **anonymously** (no signature, no cookie, `keepalive`).

The hub accepts at most 64 views and 8 KiB per report, clamps each view's values (`count` ≤ 100 000, `blocked_ms` ≤
3 600 000, `max_bucket` ≤ 6), counts a view type it does not know (a newer client) as `other`, and adds the values to
`hub.ui_health_daily` per UTC day, version and view type (`reports` counts the reports). Nothing about the sender is
stored (no user, org, device, address); only the version the hub serves (its own, the web client's `config.version`)
is kept by name, every other version (a tab of an older build, an invented one) counts as `other`; the reports of a
day are added under an advisory lock of that day; rows older than 90 days are deleted (job
`telemetry.ui_health_purge`, hourly); the anonymous rate limit (30/min per source address) applies. With very few users a day's counter may in practice belong to one
person; it still names no person, task or content.

Platform operators (`platform:inviter`) read the counters with `GET /v1/platform/ui-health?days=` (1–90, default 7;
newest day first, at most 10 000 rows) or on the hub host with `agent-hub ui-health [--days N]` (one JSON line). A view
type whose `count` or `max_bucket` rises after a release is the early warning that a list of that view does not
withstand its amount of data.

## 7. Tests

- Unit: parsers for every probe command with recorded fixtures (incl. failure outputs), textfile renderer
  (escaping, HELP/TYPE, atomic write, permissions), rollup computation, rights filtering of monitoring APIs.
- Integration: guest `/v1/metrics` in a real VM with a running session unit (cgroup values move under a CPU/memory
  load generated by the probe from §4.5 of `05-runner.md`).
- E2E (`07-testing.md`): local monitoring stack in a Lima VM with Prometheus `v3.11.0`, node_exporter `v1.8.2`
  and Grafana `12.4.2` (versions of the existing stack): node_exporter reads the runner's textfile directory via
  a scrape of the runner device, Prometheus scrapes, `promtool check metrics` on the textfile and `promtool test
  rules` for the alert expressions, Grafana provisioning loads the three dashboards and the alert file without
  errors (Grafana HTTP API), queries return series for device, VM and session of a running E2E task; the web
  monitoring screen shows the same values as the hub API.
