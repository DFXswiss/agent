# ADR-1291: The device capacity and its use per hour on the start page

Status: Accepted (2026-12-15; order of the owner).
Behind the feature switch `start_device_capacity` (ADR-906 §11; its switches are in `src/agent_hub/features.json`).
While the switch is on it amends [ADR-1189](1189-start-page-net-free.md) §1 (what stands on the start page) and §7 (one place of each view), [ADR-796](796-calm-pages.md) §9 (C2 and C6 on the start page) and [08-monitoring.md](../spec/08-monitoring.md) §6.3 (the charts of the monitoring page).
Amended 2026-12-26 by [ADR-796](796-calm-pages.md#amendment-2026-12-26-explanations-stand-behind-the-i-symbol): what the figure of the devices' chart is stands behind the i symbol.
Amended 2026-12-28 by [ADR-3861](3861-start-page-overview-only.md) (sections 1 and 3): on the start page the device charts follow the one period of the page and have no range switch; `capacity_range` and `hours_range` set the monitoring page alone.

- [KONZEPT](../KONZEPT.md): [E-30](../KONZEPT.md#e-30), [E-58](../KONZEPT.md#e-58), [E-61](../KONZEPT.md#e-61), [E-66](../KONZEPT.md#e-66), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: While the switch is on, the start page `/o/:org` shows below the chart "Net free over time" of the subscriptions the same chart of the devices, and below it two hourly bar charts of the used device capacity, per person and per kind (Claude sessions, Ubuntu VMs, CI); the monitoring page shows the two hourly charts as well.
  The hub measures them per UTC hour in a new table and tells CI VMs apart by their runtime items.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner ordered on 2026-12-15: the chart "Netto frei im Verlauf" of the device capacity (monitoring page, feature `device_capacity_charts`) belongs on the start page as well, directly below the chart "Netto frei" of the subscriptions (ADR-1189).
In the owner's words: „das sind die 2 wichtigsten Kernmarken“.
Both charts stand on the start page as equals, open, each under a clear heading, so that they are not mistaken for each other.

In a second order of the same day the owner added below the chart of the devices two hourly charts of the used device capacity: core hours per hour as stacked bars like "Token use per hour" of the subscriptions, with the same range switch.
One is split by person (who used the capacity, like "Who used how much" of the monitoring page, but per hour), the other by kind: „Claude Sessions“ (the sessions of the tasks), „Ubuntu VM“ (the work VMs) and „CI“ (the CI runs on the platform devices).
They stand on the monitoring page as well, from the same component.
The basis are the measured values (the tables of the runner usage, the CPU integrated as ADR-477 §2 does); the owner asked first to check whether CI runs are measured today and assigned to a kind, and else to add the measurement instead of estimating.

What exists and is built on:

- Existing: the chart "Net free over time" of the devices
  - Where: `CapacityChart` of `web/src/ui/screens/monitoring/CapacityCharts.tsx`, `GET /v1/monitoring/capacity`
  - What the start page takes from it: the component, the route and the range switch, unchanged
- Existing: the runner usage per person
  - Where: `agent_hub.monitoring.capacity`, the tables `runner_usage_entity` and `runner_usage_2h` (migration `20261215032233_runner_usage`)
  - What the hourly charts take from it: the person and workgroup of each session and work VM, and the integral of the CPU
- Existing: the CPU of the CI runs
  - Where: a CI VM is a work VM of the scope `ci` (16-ci-runners.md §17); the runner samples it like every work VM (`agent_runner.metrics.workvm`, entity `workvm`, with the session that created the pull request), and its meter sends `runtime` items with `vm_kind` `ci` every 5 s (`agent_runner.workvm.billing_vms`)
  - What was missing: the samples do not say that a work VM is a CI VM, so the runner usage counted the CPU of every CI run as a work VM
- Added: the tables `runner_usage_hour`, `runner_usage_hour_kind`, `runner_usage_person_day` and `ci_vm` (migration `20261215132200_runner_usage_hour`), the route `GET /v1/monitoring/runner-hours`, the component `RunnerHoursChart` and the start page's part `StartDeviceCapacity`
  - Why nothing existing does the job: the runner usage keeps two-hour sums without the kind of a CI VM, and no route answers per hour

## Decision

### 1. The start page

While both switches `start_device_capacity` and `device_capacity_charts` are on, the start page of net free (ADR-1189, `web/src/ui/screens/home/NetFreeScreen.tsx`) shows, in this order:

1. the heading "Subscriptions: net free" ("Abos: netto frei", `home.netfree.heading`, level 2), then the figure and the chart of the subscriptions as ADR-1189 shows them;
2. the heading "Devices: net free" ("Geräte: netto frei", `home.devices.heading`, level 2) with the link "Open monitoring" to `/o/:org/monitoring`, then the chart "Net free over time" of the devices (`CapacityChart`, its range in the address under `capacity_range` as on the monitoring page), open;
3. below it the hourly charts of the used device capacity (`RunnerHoursChart`, section 3), open;
4. the overview of the tasks of ADR-1189 §9.

The part of the devices (`web/src/ui/screens/monitoring/StartDeviceCapacity.tsx`) belongs to the lazily loaded chunk of the screens, like the start page itself, so the first load of the app (the chunk `start`) does not grow by it; the chart code (uPlot) loads on first use as on the monitoring page.
A chunk of its own is not possible there: the release build refuses a dynamic import inside the chunk of the screens (`web/build/chunks.ts`).
While the switch is off, the start page is as ADR-1189 describes it and reads nothing of this ADR.

### 2. Rights

The part reads what the monitoring page reads, with the same rights: `GET /v1/monitoring/capacity` and `GET /v1/monitoring/runner-hours` answer a member of the organization (`org:member`) and count only the workgroups the member reads (`wg:read`), as `GET /v1/monitoring/runner-usage` does.
The start page shows the part only once the organization's log is verified for the user, so a page of an organization the user is not known as a member of shows nothing of it and reads nothing.

### 3. The hourly charts

`RunnerHoursChart` (`web/src/ui/screens/monitoring/RunnerHoursChart.tsx`) reads `GET /v1/monitoring/runner-hours` for the range of its range switch (the ranges of the capacity charts, `1h` to `90d`, in the address under `hours_range`) and draws two stacked bar charts, one bar per UTC hour, in core hours:

- "Per hour by person": one part per person, named from the organization's member list ("you" for oneself); beyond four people the first three and the hub's sum of the others ("n further people"), so every part has a colour of its own (the rule of "Token use per hour", ADR-896 §8);
- "Per hour by kind": Claude sessions, Ubuntu VMs and CI.
  Amended 2026-12-27: the first is named "Agent sessions", since the sessions of both programs count in it.

No figure of their own stands above them, so the start page keeps the six figures of ADR-1189 §9 (C14); the tooltip and the data table name the hub's total of each hour.
An hour the hub has not computed yet stays a gap, with the sentence that names from when the hours are complete; an hour not begun by the hub clock (the end of a `30d` or `90d` window) stays a gap as well, its total in the data table "–".
On the monitoring page the two charts stand below the two capacity charts, closed until asked for like them (ADR-796 C6, `urlKey` `hours`).

### 4. The measurement

`hub.runner_usage_hour` holds per workgroup, UTC hour, person and kind the core-seconds of the 5-minute rollups of the sessions and work VMs (the term `cpu_core_seconds` of `agent_hub.monitoring.rollup.COARSE_TERMS`, in `numeric`), each entity with its person and workgroup from `runner_usage_entity`; so the hours of a two-hour bucket add up exactly to its row of `runner_usage_2h`.
`hub.runner_usage_hour_kind` holds its sums per workgroup, hour and kind, `hub.runner_usage_person_day` per workgroup, UTC day and person.
The rollup pass recomputes every hour a received sample or a newly recorded CI VM touches, in the transaction of the rollups (`NAMED_HOURS`, `HOURS_FILL`), and the two sum tables from it; it back-fills the history the same way in bounded, restartable steps behind `runner_usage_entity` (`backfill_hours`, `metric_rollup_cursor.hours_before`).
A key an hour no longer holds (an entity whose kind changed) keeps its row with 0, in the pass and in the back-fill alike: no row is deleted (E-66), and nothing is counted twice.
The route reads the rows only from the back-fill's bound on and answers an hour before it, and an hour the hub clock has not reached, with null, never 0.
The newest hour counts what the rollup pass has written of it, so it lags up to one pass (5 minutes).

The kind of a work VM: `hub.ci_vm` names every CI VM by its ID and the session that bore it.
A VM ID is random: a later CI VM of another session with the ID of an earlier one is a row of its own, and a work VM of another session with such an ID stays a work VM.
Each rollup pass adds the pairs that `reservation_counter` counts with `vm_kind` `ci` and it does not know yet, with the time of the pass (`agent_hub.monitoring.rollup.CI_VMS_FILL`, by the partial index `reservation_counter_ci`).
The handler of the `runtime` item stays as it was, so the open call `POST /v1/device/outbox` (ADR-1191 §5) gets no further statement.
A CI VM whose first `runtime` item arrives after its samples - by any delay, the items and the samples drain through separate queues of the runner - is counted as a work VM only until the pass that takes it in, which recomputes every hour of its rollups.
The migration adds every VM `reservation_counter` holds with `vm_kind` `ci`: the same items, recorded since the hub keeps that counter (migration `0070_task_consumption`, whose prices start on 2026-12-02).
So CI values exist as CI from 2026-12-02 on, as far back as the hours reach (the 90 days of the 5-minute rollups); a CI run before it counts as an Ubuntu VM.
This is the measurement the owner asked for: no figure is estimated, and the runner sends nothing new.

### 5. The switch

The switch is `start_device_capacity` in `src/agent_hub/features.json`, published in `features` of `GET /v1/config` (contracts/changes/START-DEVICE-CAPACITY.md).
The route `GET /v1/monitoring/runner-hours` belongs to it: while it is off the hub is built without the route.
The recording of the four tables is not behind it: it only adds rows, and a period switched on later must already have its history.
A hub that sends no `start_device_capacity` is read as off.

### 6. One place of each view

Rule E-61 allows one presentation of a view.
The owner's order of 2026-12-15 is the owner's written exception for exactly this second place, recorded at [KONZEPT E-61](../KONZEPT.md#e-61) ("Ausnahme (2026-12-15)"): while the switch is on, the chart "Net free over time" of the devices and the hourly charts of the used device capacity stand on the start page as well, from the same components and reads as on the monitoring page.
`web/tests/ui/one-place.test.tsx` names the two modules that render `CapacityChart` and the two that render `RunnerHoursChart` with this order as the reason.
The same order is the exception from C6 (the charts open on the start page) and C2 (the start page may be higher), recorded in `REVIEW.md` and in ADR-796 §9.

### 7. The bound of 100 ms

`GET /v1/monitoring/runner-hours` reads two statements, each bounded by the caller's workgroups and the window, none by the number of people.
The first reads who used how much (`TOTALS`: the whole UTC days from `runner_usage_person_day`, the hours of the days at the window's edges from `runner_usage_hour`).
The second reads the lines (`LINES`: the kinds and the hours from `runner_usage_hour_kind`, the hours of the at most four people shown from `runner_usage_hour` by its index `runner_usage_hour_owner`), each line one row with its hours as arrays.
It was measured as ADR-1191 §2 asks, at a volume like production's; the figures are in 08-monitoring.md §6.3a.

## Amendment of 2026-12-16: the devices' total is their core-weighted average

The owner reported that "Geräte: netto frei" fell to almost 0 % on the start page and on the monitoring page as runners were added, although every device had much spare capacity.
The cause was the total of `GET /v1/monitoring/capacity`: the product of the free shares of all devices of a step, which falls with every device added (eight devices 38.9 % to 82.3 % free gave 2.56 %).
Decision:

- The free share of one device stays as it was: (1 - CPU utilisation) x (1 - RAM utilisation).
- The total of a step is the average of the free shares of its available devices, each weighted by its CPU cores: sum(cpus x free) / sum(cpus), in percent; the same eight devices give 62.93 %.
- Which devices count in a step, the sampling, the rollups and the gaps stay as they were: a step without a device, or with a device without a figure or without positive cores, is null, never 0.
- The hub computes it at read time for every range and both paths (the Python loop of at most three devices and the database's arrays for more), so the whole stored history reads by the new rule and nothing stored is rewritten.
- The chart's total line and data table column are named "All devices (weighted by cores)", and the chart says that its figure is measured headroom, not schedulable capacity, on the monitoring page and on the start page alike.
  Amended 2026-12-26: the chart says so behind the i symbol beside its heading (criterion C15).
- The subscriptions' "Net free" (ADR-1189), the hourly charts of section 3 and the scheduler are not changed.

The rule is in [08-monitoring.md](../spec/08-monitoring.md) §6.3.

## Consequences

- The start page answers the two questions the owner named first: how much of the subscriptions and how much of the devices is free, each over time.
- Who used the devices and for what is seen per hour, with the CI runs as their own kind.
- The agent tool reads the same route (`agent-platform monitoring --org <org> --runner-hours --range <range>`).
