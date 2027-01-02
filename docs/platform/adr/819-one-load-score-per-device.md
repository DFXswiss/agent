# ADR-819: One load score per device, measured every 15 seconds; the least loaded device takes the session

Status: Accepted (2026-12-08, the owner's rule E-71).
Corrected by the owner's sharpening of [E-78](../KONZEPT.md#e-78) point 6 of 2026-12-22 (ADR-2020 D-2020-14): "The work VMs of a session still start on the session's device" and "A subagent still starts on its parent's device" below are today's state, an open deviation, never a rule; packages ML-17 to ML-20 of [runner-host-inventory.md](../runner-host-inventory.md) end it.
Built with this pull request (roll-out step 1 of section 9;
step 2, the removal of the two old heartbeat counters from the contract, is the one open follow-up,
[KONZEPT part D](../KONZEPT.md#d-offen)).
Supersedes
[ADR-626](626-placement-follows-cpu-load.md) (the order, the placement log, the note and the addendum of 2026-12-07).
Replaces the order of the devices in [ADR-471](471-platform-devices-serve-every-organization.md) §4 with its addendum
of 2026-12-07 and in [ADR-075](075-resource-choice.md) §3.
Amends [ADR-631](631-a-task-moves-off-a-device-short-of-room.md)
§1 (its terms "short" and "room" were ADR-626's) and the CPU and reason parts of the contract changes DEVICE-CPU and
CAPACITY-STATE.
Amended by [ADR-910](910-a-strained-device-takes-no-new-session-while-another-has-room.md)
(2026-12-10, the owner's decision): §5 gets point 8, a strained device is not eligible for a new session while
another device has room for the session's work; the order is unchanged.
Amended by [ADR-1284](1284-the-least-strained-device-first.md) (2026-12-15): when every eligible device is strained the least strained one comes first (§4), and the hub switch `AGENT_HUB_CAPACITY_MOVE` named below is removed (the moves of ADR-631 are always on).
Amended by [ADR-1452](1452-all-work-symmetric-across-eligible-runners.md) (2026-12-16, the owner's change of rule E-71): the order of §4 is the occupancy once the device takes the work first, the score second and a turn of the devices instead of the smallest device ID; the burst of §7 and open decision 3 are resolved by counting placements one after another.
§11 names the occupancy (`occupied=`) and the decision's round (`round=`).
Where §4, §7 and §11 below say otherwise, ADR-1452 applies.
Amended by [ADR-2928](2928-a-device-takes-work-by-what-its-disk-really-holds.md) (2026-12-26): section 5, a device has room when its really free CPU, RAM and disk hold the VM, and no slot decides.
Amended by [ADR-2928](2928-a-device-takes-work-by-what-its-disk-really-holds.md) and DFXswiss/agent#3088 (2026-12-27, `contracts/changes/VM-SLOTS.md`): `vm_slots_free` of §8 is no longer reported, and no device list serves `session_limit`.
Amended by [ADR-3028](3028-a-new-session-joins-a-running-session-vm-of-its-program.md) (2026-12-26): a device where the session joins a running session VM of its workgroup and program comes before every device that would need a new VM.
Amended by [ADR-5880](5880-a-runner-device-manages-lima-vms-and-nothing-inside-them.md) (2027-01-02, rule [E-113](../KONZEPT.md#e-113)): section 8, of the refusals kept there `turn` and the room check of `vm.room` leave the device; `memory` for the VM itself, `disk`, `macos` and a VM that cannot be cloned or booted stay.

- [KONZEPT](../KONZEPT.md): [E-71](../KONZEPT.md#e-71), [E-58](../KONZEPT.md#e-58), [E-62](../KONZEPT.md#e-62), [E-66](../KONZEPT.md#e-66), [E-61](../KONZEPT.md#e-61), [§3](../KONZEPT.md#k-3)
- Deviates from DESIGN.md: no
- Summary: Every runner device measures its real CPU use and RAM use every 15 seconds and reports both in its heartbeat; the hub computes one load score per device, the larger of the two percentages, stores every measurement and places a new session on the eligible device with the lowest stored score, the smallest device ID on a tie.
  Nothing else orders the devices: every key of ADR-626, ADR-471 §4 and ADR-075 §3 is removed.
  Whether a device can take the session at all is a yes-or-no question before the order.
  The runner measures and reports; it does not rank and refuses only what is physically impossible.

## Context

The owner, 2026-12-08 ([E-71](../KONZEPT.md#e-71)): every server gets a rating of how loaded it is every 15 seconds,
made of CPU and RAM; it is measured and stored, and the server with the lowest total load in percent is always taken -
"Punkt", no further computation.
The owner judged the order of ADR-626 as completely wrong.

That order (`agent_hub.scheduler.core.ranked`, the first key that differs deciding) is: last resort, work starts
wait, catching up, CPU over the bound with a surcharge of 75 % of a core per start in flight, memory short, CPU headroom
in steps of 20 points, free RAM in steps of 8 GiB, level, free slots, free VM memory, device ID.
Its CPU figure is the
1-minute load average per core against a bound of the runner's own admission (`cpu_load_pct`, `cpu_load_max_pct`); the
load average exceeds 100 % (ADR-626 records 140 %) and counts waiting threads, so it is not the use of the CPU.
On top
of the hub's order the runner refuses a new main session by bounds of its own (`vm.lifecycle.VmManager._host_gate`,
ADR-626 addendum of 2026-12-07).
Nothing of this is stored: the hub keeps no measurement of a device's load.

What exists and is reused, what exists and is not, and why (REVIEW.md, "Use what already exists"):

- Existing element: The heartbeat `heartbeat {capacity, …}` every 15 s (`agent_runner/sync/ws.py:136` `HEARTBEAT_S`, `agent_hub/stream/ws.py:13`), stored as `device.capacity` and `device_presence.last_heartbeat_at` (`agent_hub/stream/presence.py:150`, `:163`)
  - Its job: The device's report to the hub at exactly the owner's interval, with the hub's own receive time
  - Verdict: **Reused** as the transport and the clock of the measurement.
    No new message, no new interval.
- Existing element: `vm_stat` reading of the memory the host really uses (`agent_runner/vm/capacity.py:236` `measured_used_mib`, `agent_runner/metrics/parsers.py:135` `parse_vm_stat`)
  - Its job: The RAM in use on a macOS host
  - Verdict: **Reused** for the RAM use.
- Existing element: `hub.metric_sample` rows of kind `device` (`cpu_ratio`, `mem_used_bytes`, `mem_limit_bytes`, every 15 s, `agent_runner/metrics/outbox.py`, hub migration `0001_hub`)
  - Its job: The monitoring series of the charts: sent through the outbox in batches, held back while the outbox has a backlog (`BACKLOG_LIMIT`), dropped by the runner after 48 h, stamped with the device's clock, raw rows pruned after 7 h and rolled up to 5-minute averages (`agent_hub/monitoring/rollup.py`)
  - Verdict: **Not reused** as the score's store.
    Different job: a placement input must be at the hub within one interval and judged fresh by the hub's clock, and every single measurement must stay; the series arrives late or not at all under a backlog and keeps only averages.
    Its `cpu_ratio` was a 1-second `top` sample and its stored values stay; since 2027-01-02 it is the mean between two sampling rounds from the same tick counters (contracts/changes/HOST-CPU-SPLIT.md), with its own readings.
- Existing element: `cpu_load_pct` / `cpu_load_max_pct` of the heartbeat (DEVICE-CPU)
  - Its job: The load average per core and the admission's bound
  - Verdict: **Removed** (section 9): not the use of the CPU, and the bound is a ranking of the runner's own.
- Existing element: `Candidate.fit()` of the scheduler (`agent_hub/scheduler/core.py:430`)
  - Its job: Whether and how a device has room for one more session of the workgroup
  - Verdict: **Reused** as the yes-or-no room check of the eligibility; its level no longer orders anything.
- Existing element: The waiting reasons of a task (`contracts/enums/task-states.json` `scheduling_reasons`)
  - Its job: Why a task waits
  - Verdict: **Reused**; one reason is added (`load_unknown`, section 6) because none says "online, but without a load measurement".

## Decision

### 1. The score

`score = max(cpu_use_pct, memory_use_pct)`, a whole number from 0 to 100.

This is the reading of the owner's two examples - CPU at 100 % makes the device 100 %; both at 50 % make it 50 % - by
the orchestrator of this task, not the owner's own formula: the larger of the two satisfies both examples, needs no
weight and no further number, and a device is as loaded as its scarcer resource.
The average of the two would also
give 50 for the second example but 75 for a device with the CPU at 100 % and the RAM at 50 %, against the first
example.
It is the first open decision below.

The hub computes the score from the two reported percentages (`agent_hub.scheduler.core`, one function); the runner
sends no score ([E-58](../KONZEPT.md#e-58): computations belong to the hub).

### 2. What is measured

Both figures are the real use of the whole device, capped at 100, rounded half up to a whole percent.
Neither is the
load average.

- **CPU use** (`cpu_use_pct`): the busy share of all cores over the time since the previous measurement, about 15
  seconds.
  The runner reads the kernel's cumulative CPU time counters at every regular heartbeat - the one of the
  15-second period, never an early one (see "Report") - and takes the difference to the previous reading:
  `busy = 100 x (1 - idle_delta / total_delta)`.
  - macOS (every runner device of the platform is a Mac: the host probes are `vm_stat`, `top` and `hw.memsize`):
    `host_statistics(HOST_CPU_LOAD_INFO)` of the Mach kernel, the tick counters user, system, idle and nice summed
    over all cores, read through `ctypes` from the system library.
    No program is started, so nothing blocks and
    nothing costs a second as `top -l 2 -s 1` does.
  - Linux (tests and a device of an organization that runs Linux): the first line of `/proc/stat`; idle is `idle +
    iowait`.
  - The first heartbeat after the runner starts has no previous reading and carries no CPU figure; so does a heartbeat
    whose counters cannot be read or went backwards.
- **RAM use** (`memory_use_pct`): `100 x (total - available) / total` of the host.
  - macOS: used is active + wired + occupied by the compressor of `vm_stat` (amended by ADR-953 decision 1: anonymous
    less purgeable + wired + compressor; stored values keep their formula) (`measured_used_mib`, the reading the
    admission and the device sample already use), total is `hw.memsize`; available is the rest.
  - Linux: `MemTotal` and `MemAvailable` of `/proc/meminfo`.
  - A reading that cannot be true (`plausible_used_mib`) or a failed probe: no RAM figure in that heartbeat.
    The
    120-second stand-in for a failed `vm_stat` (`VM_STAT_HOLD_S`) is not used for the score: an old figure is no
    measurement.

The measurement lives in one new module of the runner (`agent_runner/vm/hostload.py`), called by
`VmManager.report`; it starts no thread and no process and does no waiting on the event loop.

**Report.**
The heartbeat's `capacity` gains two optional whole numbers, `cpu_use_pct` and `memory_use_pct` (0-100,
`contracts/common.json#/$defs/capacity`).
Either both are present or neither: a heartbeat with only one is invalid.
The heartbeat interval stays 15 s (`HEARTBEAT_S`), which is the owner's interval ("alle 15 Sekunden gemessen"), and
the device measures with that regular heartbeat only:

- **An early heartbeat carries no measurement.**
  The VM area sends a heartbeat at once when a VM changes its state
  (`WsClient.beat_soon`, so the hub's start estimate is current).
  Such a heartbeat does not read the CPU counters and
  carries neither figure; a measurement over the fraction of a second since the previous heartbeat would be no
  15-second figure, and more than one row per 15 s would be stored.
  The hub keeps the stored score: a heartbeat
  without the two figures is valid, stores no row, and the freshness still counts from the last measurement.
- **An early heartbeat never moves the regular one.**
  The regular heartbeat stays due 15 s after the previous regular
  one, whatever is sent in between and also over a reconnect (`WsClient._due`), so a measurement over a window of 15 s
  exists every 15 s.
- **A split heartbeat carries the measurement once.**
  A heartbeat with more sessions or VMs than one frame holds is
  sent as several frames, each with the capacity (ADR-088 §3); only the first frame carries the two figures
  (`sync.ws.split_heartbeat`), because the hub stores a measurement for every frame that carries one.

The hub stamps a measurement with its own clock when it receives the heartbeat; the device's clock is not used.

### 3. Storage

One new table of the hub, by the migration rules (`.agent/migrations.json`: the series `hub` is numbered, so the
migration is `NNNN_device_load.sql` with the number that is free when the implementation is written; there is no
`.agent/migration-ids.json`):

```sql
CREATE TABLE hub.device_load (
  device_id      uuid        NOT NULL REFERENCES hub.device (id),
  measured_at    timestamptz NOT NULL,           -- the hub's clock at the receipt of the heartbeat
  cpu_use_pct    smallint    NOT NULL CHECK (cpu_use_pct BETWEEN 0 AND 100),
  memory_use_pct smallint    NOT NULL CHECK (memory_use_pct BETWEEN 0 AND 100),
  score          smallint    NOT NULL CHECK (score BETWEEN 0 AND 100),
  PRIMARY KEY (device_id, measured_at)
);
```

- **Append-only.**
  Every heartbeat that carries a measurement adds one row, in the transaction that refreshes the
  presence and `device.capacity`.
  When the connection ended before its heartbeat was recorded, the row is added alone, with the time the heartbeat arrived at.
  No job prunes, rolls up or replaces a row, and the foreign key has no `ON DELETE
  CASCADE` ([E-66](../KONZEPT.md#e-66)).
  `agent_hub/storage/bounds.py` lists the table as kept without a bound, with
  its growth: 5 760 rows per device and day, about 2.1 million per device and year, on the order of 150 MB per device
  and year with its index.
  The backup exports it (`agent_hub/backup/tables.py`).
- **The current score** of a device is its newest row.
  So that a placement reads no history, `hub.device` gains
  `load_score smallint NULL` and `load_measured_at timestamptz NULL`, written with the row; they are a copy of the
  newest row, never a second source (the history is the truth, a test compares them).
- **A heartbeat without a measurement** - an early heartbeat, a later frame of a split heartbeat, a failed
  measurement - adds no row and leaves the two columns as they are: the score counts from its last measurement and
  stops being fresh when none follows (section 6).
  So one row per device and 15 seconds is stored, which is the
  growth named above.
- **The two figures are not part of the stored `device.capacity`.**
  The history and the two columns hold them; the
  hub leaves them out of the capacity it stores and compares (`agent_hub.stream.presence.heartbeat`), so a heartbeat
  without a measurement does not look like a changed capacity, and the `capacity` object of a device row of the API
  carries neither - the row's `load` does (section 9).
- **Values stored under the old formula** (REVIEW.md, "A new formula, old data"): there are none to convert.
  The
  order of ADR-626 was computed at every placement and stored nothing (its section 3).
  The stored `device.capacity` of
  a device still holds `cpu_load_pct` and `cpu_load_max_pct` of its last heartbeat before the change: the hub reads
  neither any more (`Capacity.of` takes only the keys it knows), a test pins that such a stored object gives no score
  and no CPU figure, and the device's next heartbeat replaces the object.
  The monitoring series `cpu_ratio` of
  `hub.metric_sample` and its rollups keep their values; this decision left their formula as it was, and HOST-CPU-SPLIT changed it on 2027-01-02.
  The history table starts empty: no row is
  invented for the time before.

### 4. The order

`choose` places a new session on the eligible device (section 5) with the **lowest stored score**; among devices with
the same score the **smallest device ID** wins.
That is the whole order.

Removed from the order, each with everything that only served it:

- Key of ADR-626 / ADR-471 / ADR-075: last resort (level 4)
  - Code: `LAST_RESORT`, `Fit` level 4
- Key of ADR-626 / ADR-471 / ADR-075: work starts wait
  - Code: `Candidate.work_waits`, `load.work_waits`, `load.fresh_queues`, `WORK_WAIT_SECONDS`
- Key of ADR-626 / ADR-471 / ADR-075: catching up
  - Code: `Candidate.catching_up` (the column `device_presence.inbox_drained` stays, it is written by the pull)
- Key of ADR-626 / ADR-471 / ADR-075: CPU over the bound with the starts in flight
  - Code: `Candidate.cpu_over`, `cpu_headroom_pct`, `cpu_load_pct`, `Candidate.starting`, `load.starting`, `load.STARTING`, `SESSION_LOAD_PCT`, the `starting` part of `reschedule.booked`
- Key of ADR-626 / ADR-471 / ADR-075: memory short
  - Code: `Capacity.memory_short` as a key (the capacity warning itself stays, section 9)
- Key of ADR-626 / ADR-471 / ADR-075: CPU headroom in steps of 20 points
  - Code: `CPU_STEP_PCT`, `_best`, `_group`
- Key of ADR-626 / ADR-471 / ADR-075: free RAM in steps of 8 GiB
  - Code: `SPACE_STEP_MIB`, `Capacity.host_free_mib` as a key
- Key of ADR-626 / ADR-471 / ADR-075: level (a running VM of the workgroup first)
  - Code: the level as a sort key
- Key of ADR-626 / ADR-471 / ADR-075: most free slots, most free VM memory
  - Code: both sort keys

A workgroup's running VM is no key of this order.
It decides before the order: while a running session VM of the session's workgroup and program can take the session, only the devices with such a VM are compared ([ADR-3028](3028-a-new-session-joins-a-running-session-vm-of-its-program.md)).

The decision still follows from its inputs alone: the candidates, their stored scores and the hub's clock for the
freshness.
Every path that chooses a device for a main session uses it (`core.choose`): a new task, a follow-up after
a stop, the next attempt after a refusal (`sessions.retry`), re-scheduling (`scheduler.reschedule`) and the device
failover (`failover.sweep.target`).
A subagent still starts on its parent's device and is not placed by the order.

### 5. Eligibility: yes or no, never an order

A device can take the session when **all** of these hold; a device that fails one is not a candidate, whatever its
score:

1. **Online**: its connection has not ended, its last heartbeat is within `AGENT_HUB_DEVICE_ONLINE_SECONDS`, and no
   platform operator closed it for new sessions (`load._rows`, unchanged).
2. **Assigned**: an active device assigned to the workgroup, directly or through the organization, an active member
   of the organization, and not a self-joined platform device of an organization without platform access (unchanged).
3. **Keys**: it holds the wraps it needs (`Candidate.keys`, unchanged).
4. **Paid**: not a platform device of an organization whose credit is used up (`Candidate.unpaid`, unchanged).
5. **A fresh score** (section 6).
6. **Room for the session** (`Candidate.fit()`, the existing arithmetic, as a yes or no): a VM of the workgroup on the
   device with room - running, stopped or in another state, after the workgroup's sessions placed there without a VM
   yet - **or** a new VM is possible: a ready pool VM or a free slot (`pool_ready`, `vm_slots_free`, after the new VMs
   the pending sessions need) and, when the device reports `disk_free_mib`, at least `NEW_VM_DISK_MIB` free.
   The
   slots are the runner's statement that the RAM for a VM is physically there (section 8).
   Which of the cases applies
   still gives the countdown estimate (`estimate_ms`) and nothing else.
7. **Not refused since its last report.**
   A device that refused a session for lack of capacity
   (`capacity_exhausted`) is no candidate for that session's workgroup, and has no free slot and no pool VM for any
   workgroup, until its next heartbeat after the refusal.
   Then it is judged from its report like every other device.
   This replaces both refusal rules of today: the device-wide one stays as it is (`load._capacity(stale=…)`), and the
   workgroup's one (`Candidate.refused`: sticky until another session of the workgroup is placed there, with level 4
   as its way out) becomes the same one-interval rule.
   There is no last resort: when no device is eligible the
   session waits and is placed with the next report that makes one eligible.
8. **Room for the session's work while another device has it** (added by
   [ADR-910](910-a-strained-device-takes-no-new-session-while-another-has-room.md), the owner's decision of
   2026-12-10; only for a new session, `core.choose`): a *strained* device (`Capacity.strain`: VMs wait in its queue,
   no free slot after its pending sessions' new VMs and no ready pool VM, or its free or promisable RAM is short) is
   not a candidate while a device that passed points 1-7 is not strained; when every such device is strained, all stay
   candidates.
   The order is unchanged.
9. **Its starts do not keep failing while another device's do not** (added by the addendum of 2026-12-11 of
   [ADR-371](371-stuck-tasks-the-platform-repairs-itself.md), rule E-78 point 6; for every placement, also the targets
   of ADR-631, `core.judge` with and without strain): a device with three or more sessions whose start failed in the
   last 30 minutes - a start cause the runner reports (also `delivery_failed` of the first prompt) or a start the
   hub's watchdog ended `stalled`, before the
   session ever worked, or a work VM request that failed `upstream_error` (`agent_hub.scheduler.health`; `03-api.md` §4.6.2 point 8) - is not
   a candidate while a device that
   passed the points before has fewer than three; when every such device has three or more, all stay candidates.
   The
   order is unchanged.
10. **Its runner is not delayed while another device's is not** (added on 2026-12-26 by the owner's order of that day,
    after a device with a free machine and a runner at its limit took 36 further sessions): a device on which three or
    more prompts wait longer than 10 seconds for their delivery, measured by the hub from its own rows
    (`agent_hub.scheduler.delivery`; `03-api.md` §4.6.2 point 9), is not a candidate of a new session while a device
    that passed the points before has fewer than three; when every such device has three or more, all stay candidates.
    Since 2027-01-01 a device whose reports reach the hub more than 5 minutes late counts as delayed too: its starts
    wait without a waiting prompt, so the count of the prompts alone missed devices that were 1 to 2 hours behind.
    So does a device whose reports stopped: its heartbeat names a session further on than the hub reads, for more than 5 minutes (`agent_hub.failover.watchdog.unheard`).
    Its last report is no measure of that delay, since it came before the standstill.
    A device that has nothing to report is not delayed.
    For a move, a child, a placed test run, a placed work VM, a CI check, a central build, the build of a VM image and a measuring VM it comes after every other device instead and still takes the work when no other one has room.

**An attempt after a failed start** (the addendum of point 9): the platform's attempt of ADR-371 whose session failed to
start avoids that session's device - it is left out of the devices points 1-10 found eligible while another of them
remains (`core.choose(avoid=...)`) - and takes it again only when none remains.
A chosen device (below) on which
the session failed to start is no preference for that attempt: it is avoided like any other device.

**A chosen device** (`placement`, a pinned task): it is taken while it is eligible among all candidates (strain counts against it while another device is not strained); its score is logged
and decides nothing.
With a chosen VM only that VM's room counts.
Otherwise the decision is made among all candidates
as without a choice (changed by rule E-78 point 6, pull request #960: a chosen device is a preference, never a bond).

Points 5 to 7 and the chosen device are simplifications this ADR decides; each is listed under the open decisions.
There are no further exceptions (point 8 is the owner's decision recorded in ADR-910, point 9 and the attempt after
a failed start are rule E-78 point 6 recorded in the addendum of 2026-12-11 of ADR-371, point 10 is the owner's order
of 2026-12-26).

**No candidate.**
The reasons of today stay (`device_offline`, `placement_offline`, `credit_exhausted`,
`keys_pending`, `capacity_exhausted`, `placement_full`, `no_device`, `platform_access_required`).
One is added,
section 6.
(Changed by rule E-78 point 6, pull request #960: `placement_offline` and `placement_full` are no longer
given, a chosen device being a preference; they stay known reasons of stored tasks.)

### 6. A device without a fresh score

A score is **fresh** while `load_measured_at` is at most 30 seconds - two intervals - before the hub's clock
(`LOAD_FRESH_SECONDS = 30`, a constant beside the order, both times from the hub's clock; the two existing windows it
stands beside are named below in this section).

- A device without a fresh score is **not eligible**.
  The hub never falls back to an older score, to another figure
  or to a default.
- It is visible: the placement log names it (`<device>:stale` with the age, or `<device>:none` for a device that
  never reported one, section 11), and the device lists show it (section 10).
- When devices are online, have the keys and are paid, and none of them has a fresh score, the task waits with the new
  reason **`load_unknown`** (category `waiting_for_device`; German "Kein Gerät meldet seine Auslastung", English "No
  device reports its load"); for a chosen device the same reason.
  It is placed by the re-scheduling that every
  capacity report already triggers, or by the 15-second sweep.
- A runner of a release before this change sends no measurement and is therefore never eligible.
  The roll-out
  (section 9) releases the hub first - it accepts both forms of the heartbeat - and the devices right after: an
  older hub closes a new runner's connection (1008) for the counters `cpu_use_pct` and `memory_use_pct` it does not
  know.
  Until a device is updated it stays connected and takes no new session.

**The window is one of its own, beside two existing ones with other jobs** (REVIEW.md, "Use what already exists": a
time window).
Neither is reused, and each keeps its job:

- Existing window: `agent_hub.monitoring.read.STALE_SECONDS` (60 s) with `is_stale`
  - Its job: The monitoring display: whether the newest sample of a chart series is current.
    Those samples are stamped by the device's clock and arrive through the outbox, late under a backlog, hence four intervals.
  - Why it is not the freshness of a score: A score is stamped by the hub's clock at the receipt of the heartbeat and decides a placement: 60 s would place on a measurement four intervals old, and `is_stale` reads a sample's `ts`, not `load_measured_at`.
- Existing window: The presence online window (`HubConfig.device_online_seconds`, `AGENT_HUB_DEVICE_ONLINE_SECONDS`, default 30 s, at most 3600 s; `scheduler.load.online_after`)
  - Its job: Whether the device is connected: its last heartbeat of any content is recent enough.
  - Why it is not the freshness of a score: It does not say whether the load measurement is current: a heartbeat without a measurement keeps a device online while its score ages, and an operator may set the window to an hour.
    The freshness must stay two measurement intervals whatever that setting is.

The two default values are equal (30 s) and the jobs are not, so `LOAD_FRESH_SECONDS` is a constant of its own and
follows no setting.

With the default online window of 30 seconds a device that stopped sending heartbeats goes offline at the same moment
its score stops being fresh; the rule of its own matters for a device that sends heartbeats without a measurement and
for a hub whose online window is set longer.

### 7. Many sessions within one interval

Every session placed between two measurements sees the same stored scores, so **all of them go to the same device**,
the one with the lowest score, as long as it stays eligible.
The hub applies the rule literally: it adds nothing to a
score for the sessions it just placed, it keeps no counter of starts in flight for the order, and it builds no other
correction.
`reschedule.booked` still books the pending session and the slot of each placement of a round, because
that is room (eligibility 6), not order.

What that means, with the figures of ADR-626 (0.74 cores per working session with its work VMs; devices of 36, 36 and
12 cores):

| Sessions that land on one device before its score moves | 36 cores | 12 cores |
|---|---|---|
| 1 | +2 points | +6 points |
| 5 | +10 points | +31 points |
| 10 | +21 points | +62 points |
| 20 | +41 points | 100 (capped; +123) |

How many land there: on 2026-12-04 a device took 107 sessions in 13 minutes (ADR-626: its load average went from 72 %
to 140 %), about 8 per minute, 2 per interval.
And the score does not move with the next measurement: a session adds
CPU only once it works and its work VMs run, one to three minutes after its placement (ADR-626, "Consequences"), which
is 4 to 12 intervals.
At that rate 8 to 25 sessions land on the device with the lowest score before its score shows
the first of them: +17 to +51 points on a device of 36 cores, and a device of 12 cores is at 100 % after 16.
The
score cannot exceed 100: two devices at 100 tie, and the device ID decides between them.

What bounds it is the eligibility, not the order: a device without room for the session's VM is no candidate, and the
runner refuses what is physically impossible (section 8).
REVIEW.md names "a choice that ignores starts in flight" as
a recurring defect; here it is the owner's rule taken literally and recorded as such, and it is an open decision
below.

### 8. The hub decides alone; what the runner still refuses

The runner measures and reports.
It does not rank devices, it does not compare itself with a bound to send a session
away, and it does not guess the hub's next attempt ([E-62](../KONZEPT.md#e-62)).

**Removed** from the runner (ADR-626 addendum of 2026-12-07 and what it rests on):

- `vm.lifecycle.VmManager._host_gate`, its lock context `_GATED`/`_gating`/`_ungate` and the call in `ensure_vm`; the
  refusal names `host_cpu` and `host_memory`; the log line `vm.host_last_resort`.
- `vm.records.refused_before` and the use of the hub's `resume_from` to tie a refusal to the next attempt.
- `vm.capacity.Capacity.measured_short` (the "less than a tenth really free" bound for sessions).
- The CPU verdict in the report: `VmManager.report` no longer computes `cpu_short`, `capacity.compute(cpu_short=…)`
  no longer sets the free slots to zero for the CPU, and `cpu_percents` and the two heartbeat fields go (section 9).
  `vm_slots_free` then says only what the RAM holds.
- The refusal of a **placed session's** VM for the CPU: the VM of a session the hub placed passes no CPU check
  (`VmManager._take_slot`), so the admission never answers `cpu` for it.
  A session the hub placed is not sent back
  because the device finds itself busy.

**Stays, although it reads the CPU** (none of it judges a placed session):

- `vm.capacity.cpu_load_per_core`: the doctor prints it (`doctor/cli.py`), and it is the admission's stand-in where
  no CPU sample is measured (`admission.py`).
- `Admission.cpu_ok(SESSION)` and the session branch of `cpu_numbers`: the warm-pool refill uses them (`vm/pool.py`),
  a speculative start of the device's own that needs one idle core.
  It is no placement and sends no session away.

**Kept**, because the session physically cannot start:

- `memory`: the RAM for the VM is not there - the new VM does not fit into the room above the host's reserve
  (`Capacity.fits`), and the workgroup's VMs on the device measured no room for one more session
  (`vm.room`).
  `turn` stays with it: freed RAM that waiting VM requests already hold is not there either.
- `disk`: not enough free disk for the VM.
  `macos`: the licence limit of two macOS VMs per Mac.
- A VM that cannot be cloned or booted.

Each is answered `capacity_exhausted` with its reason and logged (`vm.slot_refused`) as today; the hub then applies
eligibility 7.

**Not changed here:** the admission's queue and pace for work, browser, test and CI VMs (`Demand.booting`,
`START_CORES`, `SESSION_CORES`, `CPU_LOAD_MAX_PERCENT` for those kinds).
They start on the device of their session,
so they are no placement and send no session away.
Moving those rules to the hub is the plan of the inventory of
pull request #820 (its package WP-LOAD and the items it lists for this pull request), not part of this decision.

### 9. Contracts

`contracts/changes/E-71.md` records the change; both validators (the runner's and the hub's, with
`agent_hub/stream/ws.py` `OPTIONAL_CAPACITY_KEYS`), the fixtures and the vectors change with it.
The signed enrollment
bodies keep the five base counters, so no vector of a signed body changes.

**Added**

- `common.json#/$defs/capacity`: `cpu_use_pct`, `memory_use_pct` (whole numbers 0-100; both or neither).
- Every device row of the API (`org-devices`, `workgroup-get`, `workgroup-device-candidates`, `monitoring-overview`,
  `platform-fleet`; `Capacity.fields`): `load`, either null (the device never reported a measurement) or `{score_pct,
  cpu_pct, memory_pct, measured_at, fresh}`.
  The hub serves `fresh`, so no client judges the age a second time.
- `contracts/enums/task-states.json`: the scheduling reason `load_unknown` in the category `waiting_for_device`.

**Removed**

- `common.json#/$defs/capacity`: `cpu_load_pct`, `cpu_load_max_pct`.
- `common.json#/$defs/capacity_reasons`: the value `cpu` (the warning's CPU half was that comparison).
- Every device row of the API: `cpu_use` (`load_pct`, `bound_pct`, `short`, `share`, `cores`, `load_cores`,
  `bound_cores`); `load.cpu_pct` replaces it.

**Kept**

- `capacity_low` with the reasons `memory`, `promised`, `queued`, `slots`, and `memory_use`: they say whether a new
  VM has room, which is the yes-or-no side.
  They order nothing any more.
- The memory counters of CAPACITY-STATE and the counters of ADR-075 §2: the runner's own admission and the room check
  use them.
  The runner setting `CPU_LOAD_MAX_PERCENT` stays for the work and CI VM queue (section 8).

**Fixtures**

- `ws/device/heartbeat`: valid `load` (both figures), `load-bounds` (0 and 100) and `cpu-load-removed`
  (`contracts/fixtures/ws/device/heartbeat/valid/cpu-load-removed.json`: the tolerated old form of step 1 below, a
  heartbeat that still carries `cpu_load_pct` and `cpu_load_max_pct`; it moves to the invalid ones in step 2).
  The
  refusal fixtures of the new figures are the invalid `load-cpu-only`, `load-memory-only` (only one of the two),
  `load-over-100`, `load-negative` and `load-fraction`.
  The valid `memory-queue` loses the two old counters; the
  valid `cpu-load` and the invalid `cpu-load-fraction` go with the counters they tested.
- `api/org-devices.response`: valid `load` and `load-null`; invalid `cpu-use-removed` (a row with `cpu_use`) and
  `capacity-reason-cpu-removed`; the existing fixtures of the five device lists lose `cpu_use` and the two counters
  (the grep of section "Files to change" lists them).

**Roll-out, two steps; within step 1 the hub first, then the devices.**
The hub's heartbeat check closes a connection
with an unknown capacity counter (1008).
An older hub would therefore close a new runner for `cpu_use_pct` and
`memory_use_pct`, so the hub (with the web) is released first and the devices right after; and a runner of the old
release sends the two removed counters, so the order of the two steps matters as well:

1. *This pull request.*
   The hub accepts `cpu_use_pct` and `memory_use_pct`, stores the history and the score, places
   by the new order and serves `load`; the runner sends the two new figures and no longer the two old ones; the API
   and the web lose `cpu_use` and the reason `cpu` at once (hub and web are released together).
   For this one step the
   hub still **accepts and drops** `cpu_load_pct` and `cpu_load_max_pct` in a heartbeat - they are not stored, not
   served and not read (a test pins each) - so a device that still runs the old runner stays connected.
   It reports no
   measurement, so it has no score and takes no new session until it is updated (section 6): the devices are updated
   right after the hub.
2. *The follow-up, once every device reports a score* (visible in the device list): the two counters leave the
   contract and the hub's accepted set, and the fixture `cpu-load-removed` moves from the hub's tolerated forms to
   the invalid ones.
   Until then the pull request of step 1 names this as its one remaining old form (REVIEW.md, "A
   removed kind stays behind").

### 10. Display

One figure, the score in percent, wherever a device is shown - and each view in its one place
([E-61](../KONZEPT.md#e-61), ADR-760 of the open pull request #760 for the device card):

- **Web, devices page** (`web/src/ui/screens/devices/Capacity.tsx`): the device card shows "Auslastung 63 %" / "Load
  63%" as its first capacity figure, with the two inputs as its two bars - CPU use and RAM use in percent of the
  whole device - in place of today's CPU bar (load average against the bound).
  The three percentages are written
  for the reader's locale through `Intl` (`formatPercent` of `web/src/core/monitoring/units.ts`, the formatter of the
  monitoring and the calm pages; criterion C10 of [ADR-796](796-calm-pages.md)), so English reads "63%" and German
  "63 %"; the catalogs hold no percent sign.
  The memory bar of the VM budget
  (`memory_use`) and the badge of the capacity warning stay as they are: they show room, not load.
  A score that is
  not fresh is shown greyed with "keine aktuelle Messung" / "no current measurement"; a device that never reported
  one shows a dash.
  No second card, list or page shows the score.
- **Web, platform fleet** (`PlatformFleetScreen.tsx`): the page of one device of the platform operator's fleet
  (`/platform/fleet/:device`, since the calm pages of [ADR-796](796-calm-pages.md) the place of every value the
  former device row showed), which names the capacity warning, also names the score beside it, read from the same
  field `load` of the API through the one shared component of the device card (`LoadFigure.tsx`); that page is the
  existing place of that device for the operator and gets no new view.
  The rows of the landing page and of the full
  list keep the columns ADR-796 gave them and show no score.
  **The monitoring page** (`MonitoringScreen.tsx`) shows no device row and no
  capacity warning of a device - it counts the warnings and links to the page "Devices" - so it shows no score: the
  device card holds it (one place, [E-61](../KONZEPT.md#e-61)).
  The check `web/tests/ui/one-place.test.tsx` names
  `LoadFigure` with exactly these two renderings (`KEPT`), so a third one fails.
  **Replaced by [ADR-3035](3035-the-fleet-page-shows-one-state-and-one-load-figure.md):** the fleet pages show no
  score any more and no longer render `LoadFigure`; each device row and the device's page show its one load figure
  (`load_use`, 100 less the free figure, the use of the resource that binds it) instead, and the landing page has a
  load column.
  The device card stays the score's one place, so `KEPT` no longer names `LoadFigure`; the rest of this section, the
  device card and the monitoring page, stands.
- **Agent tool** (`src/agent_platform/devices.py`, `device list`): the tool prints JSON, not a table, so there is no
  column.
  Each device's `hub` part carries the hub's `load` object as it came - `score_pct`, `cpu_pct`,
  `memory_pct`, `measured_at` and `fresh` - or `null` for a device that never reported a measurement; a score that
  is not fresh is the object with `fresh: false`.
  The tool computes and judges nothing of it.
  `cpu_use` leaves the
  output and `guide.md`, which describes `load`.
- A history chart of the score is not part of this decision; the rows are stored and can be shown later in the
  device's one place.

### 11. The placement log

Every placement writes one line at INFO on the logger `agent_hub.scheduler` (the logger and its handler stay,
`agent_hub.cli.log_config`):

```
scheduler.placed session=<id> device=<id> score=<n> new_vm=yes|no pinned=yes|no candidates=<device>:<score>,... not_eligible=<device>:<reason>,...
```

- `candidates`: every eligible device with the score the decision used, in the order of the decision (lowest score
  first, then device ID); the first one is the chosen device.
  `-` never occurs here: a placement has at least one.
- `not_eligible`: every other device of the workgroup with the first reason it failed on, in the order of section 5:
  `offline`, `keys`, `unpaid`, `stale(<seconds>)`, `none` (never reported a score), `full`, `refused`,
  `strained(<strains joined by +>)` (point 8, ADR-910), `failing(<start failures>)` (point 9, ADR-371 addendum of
  2026-12-11), `delayed(<prompts waiting>)` or `behind(<seconds>s)` (point 10); `-` for none.
  An attempt that avoided the device its session failed to start on ends the line with
  `avoided=<device>`.
- It replaces `level=`, `cpu=<reported>+<starts_pct>/<bound>`, `starting=`, `memory_free_mib=` and
  `passed_over=<device>:<key>`, and with them `KEY_NAMES`, `_cpu_text` and `explain` in their present form.
- A session that is not placed changes the task's waiting reason as today; when the reason is `load_unknown` the hub
  also logs `scheduler.waiting session=<id> reason=load_unknown not_eligible=…` once per change of the reason, so the
  devices without a measurement are named.

The text is not part of the decision.

## What this replaces in other decisions

- Decision: [ADR-626](626-placement-follows-cpu-load.md)
  - What ends: All of it: the order (§1), the placement log (§2), "no stored figure" (§3), the note and the addendum of 2026-12-07 (runner refusal, last resort), the simulation.
    Its file is marked `Superseded by ADR-819`.
  - What stays: §4 (the size of a session VM on a small device) is a statement about a runner setting and stays as information.
- Decision: [ADR-471](471-platform-devices-serve-every-organization.md)
  - What ends: §4 "Placement: the device with the most free room" with both amendments, and the addendum of 2026-12-07 (`work_waits`).
  - What stays: §1-§3, §5-§7: a platform device joins by itself and is a candidate without an assignment.
- Decision: [ADR-075](075-resource-choice.md)
  - What ends: §3: the sentence "Order: (level, most free slots, most free VM memory, smallest device ID)" and its two amendments.
  - What stays: §3's candidates, the room of a VM, the pending sessions and the booking of a round (now eligibility); §2, §4-§7.
- Decision: ADR-049 / KOR-14 (refusals)
  - What ends: Level 4, "asked again only when no other device can take the session".
  - What stays: A refusal is answered `capacity_exhausted` and the next attempt is placed again; the device-wide rule until its next heartbeat.
- Decision: [ADR-631](631-a-task-moves-off-a-device-short-of-room.md) §1 (behind `AGENT_HUB_CAPACITY_MOVE`)
  - What ends: "Short" and "room" in ADR-626's terms (`cpu_over`, the headroom step, `host_free_mib` as a rank).
  - What stays: The existing definition of `03-api.md` §4.6.2, unchanged: a device is short while its capacity warning is on and its VM start queue (VM-QUEUE, `hub.device_vm_queue`, not stale) holds a work start (kind `work`) that waits longer than `SLOW_QUEUE_SECONDS` (60 s).
    "Short" is ADR-631's term for moving what a task already has, not a key of the placement.
    A device has room for a task as `03-api.md` §4.6.2 says (a candidate of the scheduler for the task's main session, its capacity warning off, its `memory_free_mib` covering the task's work VMs plus everything booked there); a candidate is a device that is eligible (section 5), and among several devices with room the one with the lowest score is the target.
    The pull requests #672, #674 and #675 built ADR-631 in ADR-626's terms and were merged before this one; the merge of `develop` into this pull request moved their code to these terms: `agent_hub.capacity.room` (`is_short`, `eligible`, `has_room`, and what the scheduler no longer needs:
    the judging of a queue entry with `SLOW_QUEUE_SECONDS` and `waited_long`, and `fresh_queues`, the reader that lets the database judge a sample's time within the stale bound of the hub's clock, behind or ahead - the one reader of the queue for short, also for the job `capacity.rebalance`), `agent_hub.handover.target` and `agent_hub.operations.placement`, with their tests.
- Decision: [ADR-364](364-vms-on-demand-the-real-host-is-the-only-limit.md) step F1, DEVICE-CPU, CAPACITY-STATE
  - What ends: `cpu_load_pct`, `cpu_load_max_pct`, the reason `cpu`, the CPU bar against the bound.
  - What stays: The memory counters, `capacity_low` with its memory reasons, the admission by physically free RAM.
- Decision: [ADR-013](013-device-assignment-and-offline-sync.md):15
  - What ends: Its pointer to ADR-471 §4 and ADR-626 for the order.
  - What stays: The rest.

## Files to change

For the implementation session.
Line numbers are those of the base commit `c8fe5938`.
Search first for every old
statement (REVIEW.md, "A changed rule, an old text"):
`rg -n "ADR-626|cpu_load_pct|cpu_load_max_pct|cpu_over|memory_short|work_waits|catching_up|passed_over|host_free_mib|CPU_STEP_PCT|SPACE_STEP_MIB|SESSION_LOAD_PCT|LAST_RESORT|_host_gate|host_last_resort|refused_before|measured_short|cpu_use|most free room"`
(251 hits in 40 files without the ADR-626 file itself, 195 for the two counters in 46 files).

**Hub code**

- `src/agent_hub/scheduler/core.py`: the module docstring `:1-70`; constants `:82-101` (`SPACE_STEP_MIB`,
  `CPU_STEP_PCT`, `SESSION_LOAD_PCT`, `WORK_WAIT_SECONDS`), `LAST_RESORT` `:115`; `OPTIONAL_KEYS` `:118-135` (two
  counters out, two in); `REASON_CPU` and `CAPACITY_REASONS` `:138-150`; `CAPACITY_FIELDS` `:151` (`cpu_use` out,
  `load` in); `CATEGORIES` `:160-171` (`load_unknown`); `Capacity.cpu_short` `:222-227`, `reasons` `:255-261`,
  `memory_short` `:263-268`, `cpu_use` `:296-312`, `fields` `:319-332`; `Candidate` `:373-423` (`refused` becomes the
  one-interval fact, `catching_up`, `work_waits`, `starting`, `cpu_load_pct`, `cpu_headroom_pct`, `cpu_over` out; the
  score and its time in); `fit` `:430-460` (no level 4); `KEY_NAMES`, `_group`, `_best`, `_keyed`, `ranked`, `order`,
  `_cpu_text`, `explain` `:491-586`; `_reason` `:589-599`; `choose` `:602-609`.
  `ranked` is removed with the keys: no
  caller is left, and `judge` gives the eligible devices in the order of the decision.
- `src/agent_hub/scheduler/load.py`: docstring `:20-70`; `STARTING` and `starting` `:116-152`; `_rows` `:198-232`
  (the workgroup's refusal as "since the last heartbeat", `inbox_drained` out of the query, the two score columns in);
  `_waited_long`, `work_waits`, `fresh_queues` `:243-274`; `candidates` `:277-301`.
- `src/agent_hub/scheduler/reschedule.py:47-54` (`booked`: the pending session only), docstring `:7-9`.
- `src/agent_hub/sessions/lifecycle.py:8-9`, `:60` (the log line); `src/agent_hub/cli.py:71` (its comment).
- `src/agent_hub/stream/ws.py:51-76` (`OPTIONAL_CAPACITY_KEYS`), `:122-139` (`parse_heartbeat`: 0-100, both or
  neither, the two old counters dropped); `src/agent_hub/stream/presence.py:150-163` (the history row and the two
  columns in the heartbeat's transaction); `src/agent_hub/stream/service.py:474`.
- `src/agent_hub/db/migrations/NNNN_device_load.sql` (new; open pull requests #672, #675 and #384 each hold a
  `0097_…`, so take the number free at that time); `src/agent_hub/storage/bounds.py` (the new table);
  `src/agent_hub/backup/tables.py:178` (beside `metric_sample`).
- Readers of the removed names: `src/agent_hub/workgroups/read.py`, `src/agent_hub/platform/fleet.py`,
  `src/agent_hub/monitoring/read.py`, `src/agent_hub/sessions/retry.py`, `src/agent_hub/failover/sweep.py`
  (`target`), `src/agent_hub/scheduler/waiting.py`, `src/agent_hub/placement/service.py`.

**Runner code**

- `src/agent_runner/vm/hostload.py` (new: the two measurements of section 2).
- `src/agent_runner/vm/lifecycle.py`: docstring `:7-12`, `:220`; `_GATED` `:234-235`; `report` `:379-423`; the call
  of the gate `:507`; `_host_gate` `:573-613`; the booking given back `:1342`.
- `src/agent_runner/vm/records.py:312` (`refused_before`).
- `src/agent_runner/vm/capacity.py`: docstring `:25-34`; `cpu_short` `:113-115`; `capacity_low` `:130-135`;
  `measured_short` `:137-142`; `compute(cpu_short=…)` `:167`, `:193-194`; `cpu_load_per_core` `:322-326`;
  `cpu_percents` `:329-344` (`host_cpu_ratio` `:313-319` stays for the work VM queue).
- `src/agent_runner/admission.py`: docstring `:36-51`; the session branch of `cpu_ok` / `cpu_numbers` `:470-495`.
- `src/agent_runner/doctor/cli.py` (3 uses of the two counters); `src/agent_runner/metrics/counters.py` and the alert
  that reads `capacity_low` for the CPU, if any.

**Contracts**

- `contracts/common.json:786` (`capacity`), `:866-872` (the two counters), `:884` (`capacity_reasons`);
  `contracts/api/objects.json:2508`, `:2577`, `:2604-2649`; `contracts/api/org-devices.response.json:38-50`,
  `:141-143`; `contracts/api/workgroup-device-candidates.response.json`, `monitoring-overview.response.json`,
  `platform-fleet.response.json` (each 8-11 uses of `cpu_use` / `capacity_low`);
  `contracts/enums/task-states.json:14-28`.
- `contracts/changes/E-71.md` (new); a closing note in `DEVICE-CPU.md:16-19` and `CAPACITY-STATE.md:19-27`.
- Fixtures: `contracts/fixtures/ws/device/heartbeat/{valid/cpu-load.json, valid/memory-queue.json,
  invalid/cpu-load-fraction.json, invalid/memory-free-negative.json}`;
  `contracts/fixtures/api/org-devices.response/{valid/capacity-figures.json, valid/capacity-reasons.json,
  valid/cpu-load.json, invalid/without-capacity-figures.json}`;
  `contracts/fixtures/api/monitoring-overview.response/*` (6 files) and `platform-fleet.response/*` (3 files); the
  new fixtures of section 9.

**Web and tool**

- `web/src/core/org/capacity.ts:39`, `:92-137`; `web/src/core/org/devices.ts:105-109`, `:206`;
  `web/src/ui/screens/devices/Capacity.tsx:4`, `:46`, `:80`, `:158`, `:210-211`; `CapacityBadge.tsx`; `dialogs.tsx`;
  `web/src/core/monitoring/overview.ts`; `web/src/ui/screens/monitoring/{MonitoringScreen.tsx, rows.tsx}`;
  `web/src/core/platform/fleet.ts`; `web/src/ui/screens/platform-fleet/PlatformFleetScreen.tsx`; the texts of the
  reason `cpu` and of `load_unknown` in `web/src/core/i18n/{errors,lazy/countdown}.{de,en}.json`.
- `src/agent_platform/devices.py:8-9`, `:52-61`; `src/agent_platform/guide.md:800-802`.
- Doubles: `scripts/hub_test_director.py` (12 uses, `:118`), `web/e2e/helpers/director.ts`.

**Tests**

- Rewritten for the new order: `tests/platform/hub/scheduler/test_core.py` (23 tests, 36 uses of the removed keys),
  `test_reschedule.py`, `test_capacity_refusal.py` (24 tests: level 4 becomes the one-interval rule).
- Replaced: `tests/platform/hub/scheduler/test_balance.py` (the simulation of ADR-626; its successor runs the same
  three devices through `choose` and asserts the lowest score wins at every tick and the burst of section 7 as it
  is), `test_over_capacity.py`, `test_cpu.py`, `test_inbox.py` (catching up), `test_work_queue.py` (`work_waits`).
- Runner: `tests/platform/runner/vm/test_host_gate.py` (removed with the gate; `tests/platform/shard_seconds.json:944`
  names it), `test_capacity.py` (10 uses), `test_choice.py`, `test_vm_tasks.py`, `tests/platform/runner/test_admission.py`
  (the session's CPU refusal), `tests/platform/runner/sessions/test_start.py:166`,
  `tests/platform/runner/doctor/test_doctor.py`; new tests of `hostload` for macOS and Linux readings, the first
  reading, counters that go backwards and an unreadable probe.
- Hub: `tests/platform/hub/stream/test_capacity_state.py`, `test_presence_kept.py`,
  `tests/platform/hub/workgroups/test_lists.py`, `tests/platform/hub/core/test_cli.py`,
  `tests/platform/hub/test_schema.py` (the new table, no cascade); new tests: one row per heartbeat with a
  measurement, none without, the two columns equal the newest row, a stored capacity with the old counters gives no
  score, freshness at 30 s and at 31 s, `load_unknown`, the tie on the device ID, the log line.
- Hub, suites of other areas that meet the new table or the new order: `tests/platform/hub/db/test_append_only.py`
  (a row of `hub.device_load` with its device row; the owner, the writer and the replica mode change nothing),
  `tests/platform/hub/tasks/test_create.py` (the estimate is the one of the device with the lowest score; a running
  or stopped VM of the workgroup on a device with a higher score attracts no session).
- The agent tool's monitoring: `tests/platform/tool/test_inbox.py` (the shared overview fixture: `load` printed as
  it came, no `cpu_use`, no capacity warning for a CPU use of 100 %).
- Web and tool: `web/tests/ui/devices.test.tsx` (28 uses), `monitoring.test.tsx`, `platform-fleet.test.tsx`,
  `web/tests/core/org/devices.test.ts`, `web/tests/core/monitoring/*`, `web/tests/core/platform/*`,
  `web/tests/ui/one-place.test.tsx`, `web/e2e/devices/capacity.spec.ts`, `tests/platform/tool/test_devices.py`.
- `tests/platform/test_konzept.py:39`: the rule IDs must be gapless.
  E-67 is the entry of pull request #818, which
  was merged before this implementation was finished: the entry is in the concept document, so `PENDING_RULES` needs
  no `E-67`.

**Texts** (the old statement of the order or of the runner's refusal)

- `docs/platform/spec/03-api.md:399-423` (levels and order), `:436`, `:438-445` (inbox catch-up), `:483-496`
  (refusal, `vm.host_last_resort`), `:501-522`, `:540`, `:862-869` (device rows).
- `docs/platform/spec/05-runner.md:162`, `:570-588` (the host check), `:619`, `:703-712`, `:775-788`, `:842-856`,
  `:1125`, `:1179`.
- `docs/platform/spec/02-data-model.md` §2.1 (`device.capacity`, the two columns) and §2.8 (the new table);
  `docs/platform/spec/06-web.md:1837`; `docs/platform/spec/08-monitoring.md:303`;
  `docs/platform/spec/01-requirements.md` (the row E-71: "offen" becomes "gebaut").
- `docs/platform/spec/15-prerequisites.md` (the row of the waiting reason `load_unknown`);
  `docs/platform/key-model.md` section 10 (the concordance row of E-71: no key, no new key holder).
- `docs/platform/adr/626-placement-follows-cpu-load.md:3` (status); `471-…md:118-155`, `:217-251`;
  `075-resource-choice.md:385-393`; `631-…md:22-42`, `:90-107`; `364-…md:153-166`, `:263`, `:319`;
  `013-…md:15`; `539-…md:46`.
- `docs/platform/runbooks/work-vms.md:164`, `docs/platform/runbooks/vm-disk-full.md:5` (both quote the old log line).
- `docs/platform/KONZEPT.md`: E-71 "Umsetzung" and its row in part D once built; E-50 "Umsetzung" ("nimmt Sitzungen
  nach freiem Platz auf").

## Overlaps with open pull requests

- **#818** (the hub chooses the subscription of a session): takes [E-67](../KONZEPT.md#e-67) and ADR-818, edits `KONZEPT.md`
  (E-30, E-31, E-50, E-62, a new entry before part C, a row in part D) and `spec/01-requirements.md`.
  No code in
  common.
  Both pull requests insert at the same two places of `KONZEPT.md`; the second to merge resolves it by
  keeping both entries in number order.
- **#820** (inventory of hub logic on the runner): only new files in a new directory `runner-logic-inventory` of the
  platform documentation.
  It
  names this pull request as its package WP-LOAD and lists the runner items it expects here (the host check, the CPU
  bound, the capacity report).
  Section 8 covers the session placement; the work and CI VM queue stays with #820.
- **#672, #674, #675** (ADR-631 steps 3-5): `scheduler/load.py`, `spec/03-api.md`, `spec/05-runner.md`,
  `storage/bounds.py`, the texts of ADR-075, ADR-626 and ADR-631, and a hub migration `0097_…` each.
  They were
  merged first (hub migrations `0103_task_move_marks`, `0104_child_prompts`, `0105_handed_runs`), in ADR-626's terms;
  this pull request's merge of `develop` moved their code to the terms of this decision (the row of ADR-631 in "What
  this replaces in other decisions").
- **#760** (each device once in the web): `web/src/ui/screens/devices/{Capacity,CapacityBadge,DeviceCard}.tsx`,
  `web/src/core/org/devices.ts`, the monitoring screens, `spec/06-web.md`, ADR-364.
  The score goes onto its device
  card.
- **#384** (CPU health series): `src/agent_runner/metrics/*`, `monitoring/rollup.py`, a hub migration `0097_…`.
  The
  measurement of this ADR is a module outside `agent_runner/metrics/` for that reason.
- **#782** (the deletion ban in part D): the new table is append-only from its first row and adds no place to that
  list.

## Consequences

- A device's CPU and RAM decide alone.
  A small device (12 cores, 32 GB) with a low score takes sessions before a
  large one with a higher score, although one session moves its score three times as far (section 7).
- A workgroup may get a VM on every device over time, because its running VM no longer attracts its sessions: more VM
  starts (8 GiB each) than under ADR-626.
- The work VMs of a session still start on the session's device.
  A device whose work starts wait is no longer passed
  over; its score is the only signal.
- A device catching up on its inbox is no longer passed over: a prompt placed there waits behind its older events
  for the length of the catch-up.
- A device whose measurement fails takes no new session and says so; it is never placed on a guess.
- The history grows without a bound, by about 2.1 million small rows per device and year.

## Open decisions for the owner

1. **The formula.**
   The score is the larger of CPU use and RAM use (section 1).
   That is the orchestrator's reading of
   the two examples; the average of the two is the other reading that fits "beides 50 % ist 50 %".
2. **What CPU use and RAM use are.**
   CPU: the busy share of all cores over the last 15 seconds; RAM: the memory in
   use of the whole machine (on a Mac active + wired + compressed, without the file cache - amended by ADR-953: `Pages
   active` holds the recently used file cache, so the reading is anonymous less purgeable + wired + compressed) - not the load average and
   not the share of the VM budget (section 2).
   "Every 15 seconds" is read in its simplest sense: the device measures
   with its regular 15-second heartbeat only; a heartbeat sent early because a VM changed its state carries no
   measurement and the stored score stays.
3. **Many sessions at once.**
   Every session placed before the next measurement shows its effect goes to the same
   device; with the figures of 2026-12-04 that is 8 to 25 sessions, up to +51 points on 36 cores and a full device of
   12 cores.
   The rule is applied literally and nothing corrects it (section 7).
4. **Eligible means a yes or a no.** A device that is offline, unassigned, without keys, unpaid, without room for the
   VM or without a fresh score is no candidate, whatever its score; there is no last resort, and a session waits when
   no device is eligible (section 5).
5. **A chosen device.**
   A device an operator chose for a task is taken while it is eligible and its score decides
   nothing; otherwise another device is chosen (section 5 (changed by rule E-78 point 6, pull request #960: a chosen device is a preference, never a bond)).
6. **The workgroup's running VM no longer counts.**
   A session goes to the device with the lowest score also when the
   workgroup already has a running VM elsewhere, so a new VM of 8 GiB starts there (section 4).
7. **A refusal holds for one interval.**
   A device that refused a session for lack of room is no candidate for that
   workgroup until its next report, then it is judged anew; today it stays behind until another session is placed
   there (section 5, point 7).
8. **No fresh score for more than 30 seconds.**
   Such a device gets no new session and is shown as "no current
   measurement"; when no device has one, tasks wait with "No device reports its load" (section 6).
9. **What the runner still refuses.**
   Only what is physically impossible - no RAM or disk for the VM, the macOS VM
   limit, a VM that does not start; its own CPU and memory bounds for new sessions are removed (section 8).
10. **The device card.**
    "Auslastung 63 %" with a CPU and a RAM bar replaces the CPU bar against the runner's bound;
    the capacity warning loses its reason "CPU" (sections 9 and 10).
11. **The history is kept for ever**, one row per device every 15 seconds, about 150 MB per device and year
    (section 3, [E-66](../KONZEPT.md#e-66)).
12. **Devices of the old runner release** take no new session from the hub's release until they are updated, because
    they report no measurement (section 9).
13. **The list of devices to assign.**
    `GET /v1/workgroups/{wg}/device-candidates`, the list of platform devices a
    person may assign to a workgroup, is still ordered by availability (online first, then the most free VM slots,
    the most free VM memory, the device ID; `agent_hub.workgroups.read.candidates`): it is a display list, not the
    placement - the placement follows the score - and whether it should be ordered by the score as well is open.
    Amended 2026-12-26 ([ADR-2928](2928-a-device-takes-work-by-what-its-disk-really-holds.md)): after the online devices it follows the stored free figure while every online device has one, then the free RAM; no VM slots.
