# ADR-477: What every task has consumed – tokens, cost, CPU, memory, runtime

Status: Accepted (2026-12-02)

- [KONZEPT](../KONZEPT.md): [E-21](../KONZEPT.md#e-21), [E-50](../KONZEPT.md#e-50)
- Deviates from DESIGN.md: no
- Summary: Every task shows in one place what it has consumed - AI requests and tokens (per model), the real charges beside the comparison value of the usage counters, the runtime of its sessions, work VMs and dedicated Macs, the CPU core time and the memory - as the sum over all its sessions and work VMs with the breakdown per session and work VM;
  the CPU and memory are folded into durable totals per session and work VM as the rollups become final, so a closed task keeps them after the monitoring retention;
  the hub serves `GET /v1/tasks/{task}/consumption`, the task lists order by six figures (with the USD equivalent), the web shows the figures at one glance on the tab "Details" and in the tab "Consumption" (the charges themselves on the tab "Costs" only since ADR-642), the agent tool in `task usage` and `task overview --order`;
  test runs and work VM jobs show their waiting time apart from their run time, their result (lost named as lost) and the capacity they reserved, never as use;
  every task shows a USD equivalent at market prices with their source - the tokens' comparison value plus the reserved vCPUs, memory, disk and Mac time, split among the sessions that shared a VM, and the network egress of the sessions and their work VMs, each at the price of its time, a resource without a price named and left out

The owner's request (2026-12-02, verbatim): "ich will zu jedem task der auf dfx agent bearbeitet wird wissen wieviel
Kosten er verursacht hat. wieviel ki token, cpu, ram, ..."

Before this ADR the figures of a task had to be collected by hand: the usage counters per session (`usage_counter`,
the sessions tab), the charges per session (`GET /v1/tasks/{task}/charges`, tab "Costs"), the CPU and memory only as
monitoring series per session and work VM (raw samples 7 h, 5-minute rollups 90 days, ADR-111 section 3), the work VM
and Mac runtime per session from their sealed state events.
Nothing summed a task, and nothing survived the retention.

## Decision

### 1. What is summed

- **Sessions:** every session row of the task - its main sessions (also those a recovery or a failover started:
  each is its own row of the task), subagents at every depth.
  The hub needs no tree walk: `session.task_id` names the
  task.
- **AI:** requests and input, output, cache-read, cache-write and thinking tokens of `usage_counter`.
  `tokens` is
  input + output + cache read + cache write, as the charges count them (`agent_hub.billing.routes`); thinking tokens
  are shown beside it.
  **Per model:** the outbox item `usage` adds its delta also to `usage_model_counter` (session,
  model) - the item's `model`, else the session's `model_id`; migration `0070_task_consumption` takes the existing
  counters over with the session's model.
  What no model was reported for is one row with `model_id` null, so the rows
  always add up to the total.
- **Work VMs:** a work VM's samples name the session that requested it (`metric_sample.session_id`, migration 0012);
  the work VM counts for that session's task.
  A dedicated Mac has no monitoring series: only its runtime counts.

### 2. CPU and memory: folded as the rollups become final

- **The figures.**
  Per 5-minute rollup of a session or work VM: its samples cover 15 s each (the sampling interval of
  08-monitoring.md section 1), at most the bucket.
  CPU core seconds = Σ `cpu_ratio_avg` × covered seconds (1.0 = one
  core: the integral of the measured use), mean = core seconds / measured seconds, peak = max `cpu_ratio_max`.
  Memory
  byte seconds = Σ `mem_used_bytes_avg` × covered seconds, mean = byte seconds / measured seconds, peak =
  max `mem_used_bytes_max`, memory time in GiB-hours = byte seconds / 2³⁰ / 3600.
  A bucket without a value adds
  nothing and no seconds; an entity without any value is **not measured** (null), never 0.
  The mean and the peak are
  those of the monitoring series of the same entity (the series' 5-minute points weighted by their samples).
- **Durable.**
  The rollup pass (`agent_hub.monitoring.rollup.roll_up`) folds in its one transaction every rollup of a
  session or work VM that became final - its bucket starts before the start of the bucket at the raw retention's edge,
  so the pass replaces it no more - into `metric_total` (one row per entity: samples, measured seconds, the two
  integrals with their seconds, the peaks, the first and the last bucket, the session and the task, the newest egress
  counter), and moves `metric_rollup_cursor.folded_through`; the same fold records the egress of those buckets
  (section 7).
  Each bucket is folded exactly once.
  The raw samples are pruned - by the pass
  (`rollup.prune_bound`; `storage-cleanup` did so too until its phase `samples` was removed) - only up to that same
  bucket start and never beyond what was folded, so every bucket not yet folded keeps the samples that name a work VM's
  session.
  Since rule [E-66](../KONZEPT.md#e-66) (2026-12-08) pruning moves the samples into
  `hub.metric_sample_removed` instead of deleting them ([ADR-111](111-bounded-hub-storage.md) §7).
  Amended 2026-12-14 (the owner's decision B, migration `20261214164822_narrow_archives`, ADR-111 addendum B): a
  sample its bucket's rollup took in is deleted without a copy; only the others move into the archive.
  Since [ADR-3022](3022-what-the-hub-stops-keeping.md) point 9 none is copied any more.
  The first pass
  after the update folds every rollup still kept (up to 90 days back); older history is gone and stays not measured.
  Amended 2026-12-25 (#2752): a pass folds about 25,000 rollups at most (`rollup.FOLD_BATCH`), the oldest first, and
  the next pass goes on from `folded_through`; the raw samples wait for it.
- **Live.**
  A read adds the rollups after the cursor (the last hours) to the folded totals - cursor, totals and
  rollups in one statement, so one snapshot: a pass that commits meanwhile is wholly in one part - and the figures
  grow while the task works, up to the newest rollup pass (5 minutes); the web reads them again every minute while
  the task works.
  `measured_at` is the newest raw sample of the task's sessions
  and work VMs, once those are gone the end of the newest folded bucket.
- **Not attributable.**
  A work VM whose samples are gone and that has no total yet (history from before the update), a
  session the hub does not know, and a sample that arrives more than 7 hours late for a bucket without a rollup are not
  counted.
  Alternative not taken: totals per task updated by every `metrics` item of the outbox - it would put a write
  per sample on the hottest path of the hub and still need the rollup's handling of late samples.

### 3. What "cost" means

Two figures, never added and named as what they are:

- **Charged** (`charged_micro_usd`): the real charges of `hub.charge` (KOR-31, ADR-062) - tokens and VM runtime of
  platform access.
  A task on a subscription or an own key is charged 0.
- **Comparison value** (`value_micro_usd`, with `value_bases`): the usage counters' `cost_micro_usd` with their
  `cost_basis` - `provider` (what OpenRouter reported), `list_price` (an API key at list price) or
  `subscription_equivalent` (what the work would have cost at list price on a subscription).
  It is a comparison value,
  never shown as money spent.
- **USD equivalent** (`equivalent`, section 7): the tokens' comparison value plus the reserved capacity at market
  prices - a third figure, kept apart from both and named a comparison value at market prices.
  The measured CPU and
  memory use itself is not priced; it stays visible beside the priced reservation.
  The price list's
  `runtime.per_hour` (12-billing.md section 4) stays what it is: the price of the **charges** of platform VMs.

### 4. Where it is shown

- **Hub:** `GET /v1/tasks/{task}/consumption` (`task:read`, read log `read.task.consumption`; 03-api.md section
  4.11): `total`, `models`, `sessions` (role main/subagent, model, state, runtime and every figure) and `workvms`,
  newest first, at most 1000 rows each (`truncated`), the summary always over all.
- **Task lists:** `GET /v1/workgroups/{wg}/tasks?order=tokens|value|core_time|memory_peak|runtime|equivalent` - the
  largest first, then the task ID; every row then carries `consumption` (the six integer figures: tokens, comparison
  value in micro-USD, CPU core milliseconds, memory peak in bytes, session runtime in ms, the USD equivalent of
  section 7 in micro-USD; the CPU and the memory null when never measured, never 0, ordered after every measured one),
  the cursor the figure.
  The ordering figures are the sums of the hub; the runtime of work VMs and Macs (sealed) is
  not among them.
  Since 2026-12-29 (#4196) the hub keeps them in `hub.task_figure`, one row per task, and no request adds them up ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md)).
  The job `consumption.task_figures` computes them every 30 s for the tasks at work, so a list can be that much older than the tab "Consumption" of the task.
- **Web:** the tab "Details" shows the six figures at one glance as a link to the new tab "Consumption" (summary, per
  model, breakdown per session, work VM, test run and job (section 6) as a windowed list, newest first; the work VM
  and Mac runtime from their sealed events as
  in the session header); the task overview and the task list sort by each figure and then show them in the row.
  The tab "Costs" stays the charges' own page (per session the token and runtime charges, per person).
  Since
  [ADR-642](642-every-view-in-one-place.md) (2026-12-04) it is their only one: the tab "Consumption" shows the
  comparison value without the charged figure beside it.
- **Agent:** `agent-platform task usage --task` (the same answer plus the work VM and Mac runtime and the test runs
  and jobs of section 6 from the sealed events) and
  `task overview|list --order tokens|value|core_time|memory_peak|runtime|equivalent` with `consumption` per row.

### 5. Rights and data

Whoever reads the task reads its consumption (`task:read`, the right of `GET /v1/tasks/{task}/charges`); unknown,
malformed and foreign tasks answer `404 not_found` alike, so nothing crosses an organization.
The new tables hold
counters and IDs only (02-data-model.md section 2.8): `usage_model_counter` (`latest`, one row per session and model)
and `metric_total` (`latest`, one row per session and work VM) in `agent_hub.storage.bounds`; both are part of an
organization's backup (`agent_hub.backup.tables`, by the org's sessions), so a restore keeps the totals.
The same holds
for `reservation_counter` (section 7, `latest`, one row per session, VM, resource and price).
`market_price` is the
platform's list (`record`, append-only for the writer, which may only insert; prices in exact pico-USD): like the
price list it is in every org's backup, whole; the migration seeds its first entries and a restore replaces them by
the exported ones - so, unlike the price list, it carries no refuse-change trigger, which would refuse that.
The
market price list is read by admins of an organization (`GET /v1/orgs/{org}/market-prices`, `org:admin`, read log
`read.org.market_prices`).

### 6. Waiting and run time of test runs and work VM jobs

The owner's addition (decided 2026-12-02): the consumption of a task also shows the waiting time for test and work
VMs, apart from the time they actually ran.
Background: on a task of that day one test run waited 12 min 16 s for a VM
(`ready_ms` 736065 of the `test.run` result) and then ran 9 s (`duration_ms` 9066); the owner wants to see exactly
this.

These figures live only in the task's sealed events, which the hub cannot read; the web
(`core/consumption/machines.ts`) and the agent tool (`agent_platform.machines`, in `task usage` as `machines`) compute
them alike from the verified events of the task:

- **Per test run** (`test.run`, the newest state of each run): requested at (the run starts once its VM is ready,
  `started_at`, so it was requested `ready_ms` earlier), waiting until its VM was ready (`ready_ms`, measured by the
  runner from the request through the capacity queue and the boot), run time (`duration_ms`; while it runs, the time
  since its start, growing), result (`state`) and the size it reserved (cores and memory of the size, 13-work-vm.md
  section 2).
  A run still waiting for its VM has no event yet (the runner writes the first one once the VM is ready):
  it appears then, with its whole wait.
- **Per work VM job, until [ADR-3022](3022-what-the-hub-stops-keeping.md)** (`workvm.run`, the newest state of each job; what this section says of jobs and work VMs, also under "Lost", "Summary" and "Live and loading", is history except where it names the stored jobs): a work VM waits from its request to its first
  `created` state event (a VM never ready: to its end, or still waiting to now).
  The request time is the state's
  `requested_at`, which the runner now names in every `workvm.state` event of a VM a request obtained: the time the
  request came, before any wait in the capacity queue (`started_at` is the time the VM's row was made, after the
  queue); from an older runner the earliest `started_at` of the VM (for an implicit start its `starting` event, which
  comes before the queue).
  The first job of a VM waited for it (requested at = its start minus the wait); every later
  job found the VM ready (waiting 0).
  Run time `duration_ms`, result `state`, the size of its VM; a job of a dedicated
  Mac has no work VM size and no wait.
  Since [ADR-3022](3022-what-the-hub-stops-keeping.md) work VMs write no events: only the jobs stored before are counted by result and their run time summed (the agent tool also lists each), with the note that they end with that release; a work VM's time is what the hub measured (`workvms`), and its waiting time and its size are not shown any more.
- **Lost:** a test run that ended `error` with reason `vm_lost`, and a job in state `lost` (its VM was released while
  it ran), are counted and named `lost`.
- **Summary:** the number of test runs and of jobs by result and their summed waiting and run times.
  The capacity
  reserved over time is the hub's `vcpu` and `memory` quantities of the task's `equivalent` in vCPU-hours and
  GiB-hours (section 7; changed 2026-12-04, below), shown once, in the equivalent; beside the measured CPU and memory
  of section 2 the summary only notes that they are a reservation, **never use**: the use inside a test VM is not
  measured (monitoring knows sessions and work VMs only), nor inside a work VM without a measured row; the note says
  "not measured" for them (the agent tool: `unmeasured`, the number of test runs and of such work VMs).
- **Live and loading:** the web pulls these events with the work VM and Mac states (up to ten pages, newest first) and
  says "loading" or "could not be read" until they are known, never 0; when older events remain beyond the ten pages
  (ADR-086 section 1: never every page), a line says that these figures miss them.
  The jobs stored before [ADR-3022](3022-what-the-hub-stops-keeping.md) are read apart from them (up to five pages), so they never displace a test run or a Mac, and a line says when older ones are missing or some could not be read.
  While the tab is open it shows the
  task and these events as a paged list (ADR-086 section 1), so live test runs and jobs reach it (the live channel
  stores a bulk event only for a shown task) and the bounded event store keeps them before everything else; if it
  drops some all the same, a line says so.
  Each opening of the tab, "Reload" and a resync of the live channel read
  anew.
  A still starting VM's wait, a running VM's reservation, a running job and a running test run grow every second.

### 7. The USD equivalent at market prices

The owner's change of the requirement (decided 2026-12-02, verbatim): "jeder task muss auch ein USD Equivalent
ausweisen.
Alle Resourcen müssen mit USD Preisen unterlegt werden. verwende marktpreise!"
It replaces the earlier
sentence "The platform has no price for them: do not invent one and do not convert them into money."

- **What is priced, as a cloud bills it:** the capacity a VM **reserved** over the time it was held - its vCPUs,
  memory and disk times its runtime, a dedicated Mac per hour - not the measured use.
  Waiting for a VM that did not
  exist yet costs nothing (section 6 shows it as time).
  The source is the VM meter of the runner
  (`agent_runner.billing.meter`), which already attributes every running VM to sessions every 5 seconds: from billing
  interface version 2 it meters on **every device** (also an org device and while no price list is in force; the hub
  charges only a platform device's items under a price list) and names each VM's `cpus`, `memory_mib` and `disk_gib`
  in its `runtime` items.
  Since 2026-12-31 an item combines the 5-second intervals of about 120 s that differ in nothing else, within one UTC hour (ADR-062 section 3): the sums per session, person, resource and hour stay the same.
  The hub's extension handler (`agent_hub.consumption.outbox`) adds each item to
  `reservation_counter` per session, VM, resource and the market price in force.
- **A shared VM is split:** a workgroup VM evenly among the sessions holding it in each 5-second interval, a task's
  work VM or Mac among the task's sessions holding it, with the largest remainder - so the sessions' parts add up to
  the VM's time exactly and nothing counts twice; a session's own work VM, a test run's VM, a browser VM or a CI VM is
  borne by its session (the meter's existing rule, 12-billing.md section 4).
- **Market prices with their source:** `market_price` on the hub - per resource (`vcpu` per vCPU-hour, `memory` per
  GiB-hour, `disk` per GiB-month of 730 hours, `egress` per GiB, `mac` per hour) the USD price, the source (provider,
  product, region, URL), the day it was read and `valid_from`.
  A price applies from its `valid_from` on; a recorded
  quantity keeps the price in force at its time (`reservation_counter.price_id`; an interval a new price starts inside
  is split by length), so consumption already priced keeps its price.
  An admin reads the list (web: settings "Credit
  and usage"; agent: `agent-platform market-prices --org`, `GET /v1/orgs/{org}/market-prices`); the operator adds an
  entry with `agent-hub consumption price add` (all source fields required, valid-from never in the past; audited
  `consumption.price_added`).
- **The initial entries**, each read from the provider's official price list on 2026-12-02, valid from 2026-12-02:
  - vCPU USD 0.02290217 per vCPU-hour and memory USD 0.003069707 per GiB-hour - Google Cloud, Compute Engine
    general-purpose pricing, E2 custom machine type, on-demand, Iowa (us-central1): the cheapest general-purpose
    family that publishes vCPU and memory as separate unit prices (the owner's figures);
  - disk USD 0.10 per GiB-month - Google Cloud, Persistent Disk, balanced provisioned space, Iowa (us-central1)
    (`cloud.google.com/compute/disks-image-pricing`; the hourly view states USD 0.000136986 per GiB-hour, i.e. a month
    of 730 hours);
  - network egress USD 0.12 per GiB - Google Cloud, data transfer out, Premium Tier (the default), to North America,
    1 GiB to 1,024 GiB per month, Iowa (us-central1) (`cloud.google.com/vpc/network-pricing`; the first GiB of a month
    is free and larger volumes are cheaper - the equivalent takes the first paid tier);
  - dedicated Mac USD 0.65 per hour - AWS, EC2 Mac Dedicated Host `mac2` (Apple M1, 16 GiB), on-demand, US East
    (Ohio) (`aws.amazon.com/ec2/dedicated-hosts/pricing/`; AWS bills such a host for at least 24 hours - the
    equivalent prices the time held, without that minimum).
    A resource without a price in force at the time of its consumption (here: consumption before 2026-12-02 does not
    exist as reservations; later, a resource the operator never priced) is shown "without a price" and left out of
    the total, named in `unpriced`.
- **AI tokens:** one source of truth - the usage counters' `cost_micro_usd` (the provider's reported cost, or the
  model catalog's list price per model, section 3), not a second token price list.
- **Rounding:** micro-USD, like the existing cost fields; each counter row (session, VM, resource, price) is rounded
  once over its summed quantity (half away from zero, PostgreSQL `round(numeric)`), and every sum is a sum of those
  rows, so the sessions add up to the task.
- **Shown:** `equivalent` in `GET /v1/tasks/{task}/consumption` (`total` and every session: `total_micro_usd`,
  `tokens_micro_usd`, per resource quantity, amount and unpriced quantity, `held_ms`, `unpriced`); the
  task lists order by `equivalent`; the tab "Consumption" shows it first in the summary and per session, the tab
  "Details" in its one-glance line, the task list row in an `equivalent` order; always named "a comparison value at
  market prices, not money spent", beside and never added to `charged_micro_usd`.
  Amended 2026-12-26: in the tab "Consumption" these words stand behind the i symbol of the card (`consumption.info`), not beside the amount.
- **Network egress:** what a session sent (its `net_tx_bytes`: the bytes of its model requests) and what each of its
  work VMs sent (the VM's interface counter), as monitoring samples them - cumulative counters since the start.
  The
  rollup pass adds, as it folds the final buckets (section 2), each bucket's increase of the counter to
  `reservation_counter` (resource `egress`, bytes, the entity's owner as for CPU and memory), at the egress price in
  force at the bucket's start; a counter below its predecessor started again and counts from 0, as does the first one.
  `metric_total.net_tx_last` keeps the newest counter folded, where the next fold continues.
  The buckets not folded
  yet (the last hours) are added live by the read and the task list's order in the same way, so the figure grows while
  the task works.
  Priced like a cloud's egress, but measured: a VM's counter also holds its traffic to the platform.
  **Not measured**, and said so beside the figure (06-web.md section 5.2c, the guide): the other traffic of a
  workgroup VM (its `vm` series is shared by every session on it and is not split), a dedicated Mac (no monitoring
  series) and a work VM whose host reports no counter - never shown as a complete figure.
- **What history is recorded:** reservations only from this change on - a task's VM time before it has no
  reservation; egress of every rollup still kept, because the first fold reaches back up to 90 days (section 2) -
  an entity's first counter counts from 0, and what lies before the first egress price (2026-12-02) is shown without
  a price and left out of the total.

## Change (2026-12-04): the hub computes, the clients show

Owner's decision of 2026-12-04: a business figure is computed once, by the hub.
Two figures of this ADR moved from the
clients (the web and the agent tool) into the hub:

- **Reserved capacity:** the summary of section 6 no longer computes core-hours and GiB-hours from a size table of
  the client over the sealed events; the one reserved figure is the `vcpu` and `memory` quantities of the task's
  `equivalent` (section 7), and the web shows them once, in the equivalent (its "Reserved capacity" keeps only the
  note: a reservation, not use, and where the use was not measured).
  It also counts what the clients never saw (a
  session's share of a workgroup VM, a CI VM), so the figure can be larger than the one shown before.
  The table of
  sizes lives only in the hub (`agent_hub.consumption.outbox.SIZE_CAPACITY`); the answer names it as `sizes`, from
  which a client shows a test run's cores and memory.
  The waiting and run times of test runs and jobs stay with the
  clients: they come from sealed events the hub never reads.
- **The chat's usage strip** shows the hub's task totals instead of summing the per-session counters: one hub
  function (`agent_hub.consumption.totals.usage_totals`) computes the input and output tokens, `cache_tokens`, the
  comparison value with its bases and `context_share` (the current main session's share of its context window) for
  the summary of `GET /v1/tasks/{task}/consumption`, for `usage` of `GET /v1/tasks/{task}` and for `task_usage` of
  the `session` frame after each `usage` item and when a new main session is created (its context share is unknown
  until its first request, so the strip never keeps the former main session's share).
  The strip takes them from the task answer and the frames and reads
  nothing itself - the runner reports usage every 10 seconds per session, and a full consumption read per frame and
  open chat would repeat the whole computation for every reader.
  Nothing of these figures is stored: they are
  computed at every read and once per usage item, so no stored value keeps an older formula.
  Amendment of 2026-12-24 (#2517, ADR-1191): the `session` frames that carry `task_usage` after `usage` items are built once per session and push, after the push's commit and with its final figures, no longer after each item (`agent_hub.usage.outbox.publish_frames`).
  Amendment of 2026-12-25 (#2742, ADR-1191): the notification worker builds them after the push was answered (`agent_hub.usage.frames.publish`); the counters themselves are committed before the answer, so a read shows them at once.

## Alternatives

- **Pricing the measured CPU and memory use** instead of the reservation: rejected by the owner's rule - a cloud bills
  the reserved capacity over the time it is held.
- **Splitting a shared VM by measured use:** rejected - the meter already splits by holding time, exactly, and a
  session's use inside a shared VM is not separable for disk and memory reservations.
- **Pricing at read time with the newest price:** rejected - a price change would rewrite the past.
- **The hub summing waiting and run times:** not possible without a new unsealed copy of the `test.run` and
  `workvm.run` bodies; the clients already hold the verified events, as for the work VM and Mac runtime.
- **A separate consumption page outside the task** instead of the tab: rejected, the owner asked per task.
- **Converting CPU and memory into money with the VM price list:** rejected, the price list prices the charges of
  platform devices; the equivalent uses market prices with their source (section 7).
- **Showing the figures in the task header on every tab:** rejected for the one-presentation rule (06-web.md section
  12.3b): the chat's usage strip already shows tokens and cost on the tab "Chat".
  The tab "Details" is the task's
  overview and links the breakdown.
