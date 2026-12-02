# ADR-477: What every task has consumed – tokens, cost, CPU, memory, runtime

Status: Accepted (2026-12-02)

- [KONZEPT](../KONZEPT.md): [E-21](../KONZEPT.md#e-21), [E-50](../KONZEPT.md#e-50)
- Deviates from DESIGN.md: no
- Summary: Every task shows in one place what it has consumed - AI requests and tokens (per model), the real charges beside the comparison value of the usage counters, the runtime of its sessions, work VMs and dedicated Macs, the CPU core time and the memory - as the sum over all its sessions and work VMs with the breakdown per session and work VM; the CPU and memory are folded into durable totals per session and work VM as the rollups become final, so a closed task keeps them after the monitoring retention; the hub serves `GET /v1/tasks/{task}/consumption`, the task lists order by five figures, the web shows the figures at one glance on the tab "Details" and in the tab "Consumption", the agent tool in `task usage` and `task overview --order`

The owner's request (2026-12-02, verbatim): "ich will zu jedem task der auf dfx agent bearbeitet wird wissen wieviel
Kosten er verursacht hat. wieviel ki token, cpu, ram, ..."

Before this ADR the figures of a task had to be collected by hand: the usage counters per session (`usage_counter`,
the sessions tab), the charges per session (`GET /v1/tasks/{task}/charges`, tab "Costs"), the CPU and memory only as
monitoring series per session and work VM (raw samples 7 h, 5-minute rollups 90 days, ADR-111 section 3), the work VM
and Mac runtime per session from their sealed state events. Nothing summed a task, and nothing survived the retention.

## Decision

### 1. What is summed

- **Sessions:** every session row of the task - its main sessions (also those a recovery or a failover started:
  each is its own row of the task), subagents at every depth. The hub needs no tree walk: `session.task_id` names the
  task.
- **AI:** requests and input, output, cache-read, cache-write and thinking tokens of `usage_counter`. `tokens` is
  input + output + cache read + cache write, as the charges count them (`agent_hub.billing.routes`); thinking tokens
  are shown beside it. **Per model:** the outbox item `usage` adds its delta also to `usage_model_counter` (session,
  model) - the item's `model`, else the session's `model_id`; migration `0067_task_consumption` takes the existing
  counters over with the session's model. What no model was reported for is one row with `model_id` null, so the rows
  always add up to the total.
- **Work VMs:** a work VM's samples name the session that requested it (`metric_sample.session_id`, migration 0012);
  the work VM counts for that session's task. A dedicated Mac has no monitoring series: only its runtime counts.

### 2. CPU and memory: folded as the rollups become final

- **The figures.** Per 5-minute rollup of a session or work VM: its samples cover 15 s each (the sampling interval of
  08-monitoring.md section 1), at most the bucket. CPU core seconds = Σ `cpu_ratio_avg` × covered seconds (1.0 = one
  core: the integral of the measured use), mean = core seconds / measured seconds, peak = max `cpu_ratio_max`. Memory
  byte seconds = Σ `mem_used_bytes_avg` × covered seconds, mean = byte seconds / measured seconds, peak =
  max `mem_used_bytes_max`, memory time in GiB-hours = byte seconds / 2³⁰ / 3600. A bucket without a value adds
  nothing and no seconds; an entity without any value is **not measured** (null), never 0. The mean and the peak are
  those of the monitoring series of the same entity (the series' 5-minute points weighted by their samples).
- **Durable.** The rollup pass (`agent_hub.monitoring.rollup.roll_up`) folds in its one transaction every rollup of a
  session or work VM that became final - its bucket starts before the start of the bucket at the raw retention's edge,
  so the pass replaces it no more - into `metric_total` (one row per entity: samples, measured seconds, the two
  integrals with their seconds, the peaks, the first and the last bucket, the session and the task), and moves
  `metric_rollup_cursor.folded_through`. Each bucket is folded exactly once. The raw samples are pruned - by the pass
  and by `storage-cleanup` alike (`rollup.prune_bound`) - only up to that same bucket start and never beyond what was
  folded, so every bucket not yet folded keeps the samples that name a work VM's session. The first pass
  after the update folds every rollup still kept (up to 90 days back); older history is gone and stays not measured.
- **Live.** A read adds the rollups after the cursor (the last hours) to the folded totals - cursor, totals and
  rollups in one statement, so one snapshot: a pass that commits meanwhile is wholly in one part - and the figures
  grow while the task works, up to the newest rollup pass (5 minutes); the web reads them again every minute while
  the task works. `measured_at` is the newest raw sample of the task's sessions
  and work VMs, once those are gone the end of the newest folded bucket.
- **Not attributable.** A work VM whose samples are gone and that has no total yet (history from before the update), a
  session the hub does not know, and a sample that arrives more than 7 hours late for a bucket without a rollup are not
  counted. Alternative not taken: totals per task updated by every `metrics` item of the outbox - it would put a write
  per sample on the hottest path of the hub and still need the rollup's handling of late samples.

### 3. What "cost" means

Two figures, never added and named as what they are:

- **Charged** (`charged_micro_usd`): the real charges of `hub.charge` (KOR-31, ADR-062) - tokens and VM runtime of
  platform access. A task on a subscription or an own key is charged 0.
- **Comparison value** (`value_micro_usd`, with `value_bases`): the usage counters' `cost_micro_usd` with their
  `cost_basis` - `provider` (what OpenRouter reported), `list_price` (an API key at list price) or
  `subscription_equivalent` (what the work would have cost at list price on a subscription). It is a comparison value,
  never shown as money spent.
- **CPU and memory have no price.** The platform converts neither into money. A price source exists in the repository:
  the price list's `runtime.per_hour` per VM size (12-billing.md section 4) charges the **runtime** of platform VMs
  (the `runtime` outbox item, charge kind `runtime`); it is part of `charged_micro_usd` as it is booked, and it is not
  used to price CPU or memory.

### 4. Where it is shown

- **Hub:** `GET /v1/tasks/{task}/consumption` (`task:read`, read log `read.task.consumption`; 03-api.md section
  4.11): `total`, `models`, `sessions` (role main/subagent, model, state, runtime and every figure) and `workvms`,
  newest first, at most 1000 rows each (`truncated`), the summary always over all.
- **Task lists:** `GET /v1/workgroups/{wg}/tasks?order=tokens|value|core_time|memory_peak|runtime` - the largest
  first, then the task ID; every row then carries `consumption` (the five integer figures: tokens, comparison value
  in micro-USD, CPU core milliseconds, memory peak in bytes, session runtime in ms), the cursor the figure. The
  ordering figures are the sums of the hub; the runtime of work VMs and Macs (sealed) is not among them.
- **Web:** the tab "Details" shows the five figures at one glance as a link to the new tab "Consumption" (summary, per
  model, breakdown per session and work VM as a windowed list; the work VM and Mac runtime from their sealed events as
  in the session header); the task overview and the task list sort by each figure and then show them in the row.
  The tab "Costs" stays the charges' own page (per session the token and runtime charges, per person).
- **Agent:** `agent-platform task usage --task` (the same answer plus the work VM and Mac runtime from the sealed
  events) and `task overview|list --order tokens|value|core_time|memory_peak|runtime` with `consumption` per row.

### 5. Rights and data

Whoever reads the task reads its consumption (`task:read`, the right of `GET /v1/tasks/{task}/charges`); unknown,
malformed and foreign tasks answer `404 not_found` alike, so nothing crosses an organization. The new tables hold
counters and IDs only (02-data-model.md section 2.8): `usage_model_counter` (`latest`, one row per session and model)
and `metric_total` (`latest`, one row per session and work VM) in `agent_hub.storage.bounds`; both are part of an
organization's backup (`agent_hub.backup.tables`, by the org's sessions), so a restore keeps the totals.

## Alternatives

- **A separate consumption page outside the task** instead of the tab: rejected, the owner asked per task.
- **Converting CPU and memory into money with the VM price list:** rejected, the price list prices VM runtime of
  platform devices, not the use of a session; the figures stay consumption figures.
- **Showing the figures in the task header on every tab:** rejected for the one-presentation rule (06-web.md section
  12.3b): the chat's usage strip already shows tokens and cost on the tab "Chat". The tab "Details" is the task's
  overview and links the breakdown.
