# ADR-3035: The fleet page shows one state and one load figure per device, and charts of the whole platform

Status: Accepted (2026-12-26), on the owner's decision of that day.
It builds on [ADR-2928](2928-a-device-takes-work-by-what-its-disk-really-holds.md) and on the free figure of [ADR-2020](2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md) (D-2020-15): the load figure of the fleet is that free figure, never another one.

- [KONZEPT](../KONZEPT.md): [E-66](../KONZEPT.md#e-66), [E-71](../KONZEPT.md#e-71)
- Deviates from DESIGN.md: no
- Summary: Each device of Platform > Fleet has exactly one state and one percent figure of its load.
  Its details stay on its own page, and the overview shows charts of the whole platform, computed in the background.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The fleet list showed several flags per device at once, so one device could read as online and restricted at the same time.
- It showed CPU, RAM and disk side by side, while the hub places work by one free figure that abstracts all three.
- The overview had no view of the platform over time.

## Decision

1. **One state.**
   The hub computes `status.state` of every device in one pure function (`platform/fleet_state.py`) with the precedence `offline` > `paused` > `restricted` > `online`.
   `status.reasons` names every reason that applies, each with its code and, where known, the time since it holds.
   The codes are `offline`, `paused`, `capacity_low`, `below_minimum_version`, `not_active` and `not_reachable`; every code except `offline` and `paused` makes a device `restricted`.
   The existing fields of a device stay as they are.
   The page says what lies behind a reason from those fields: the device state behind `not_active`, waiting for certification apart from decertified.
2. **The states add up.**
   `summary.states` counts the devices per state and always adds up to `summary.devices`, also in an answer cut by the bound of the list.
   A device beyond the bound is classified exactly as a listed one, from the data the hub stores (its capacity, runner version, device state, pause, presence and newest sample): the hub reads its row as the list would, page by page of at most the bound and in the same parts (`fleet.unlisted_states`), so every statement stays as bounded as the device read of the answer.
   Failed starts are no reason of a state (amended after Review 2 of #3035, contracts/changes/FLEET-STATE-STARTS.md): 08-monitoring.md section 1.2 says that VM lifecycle failures are no host health, and the hub's count (`agent_hub.scheduler.health`) also counts starts without a model access because of the device.
   The first version named them as the code `start_failures`, which made a device `restricted`; now they change neither `status` nor `summary.states` and never make a device "needs attention".
   The page shows `start_failures` as a detail of the scheduling apart from the state: an i symbol beside the row's active work while the hub counted any, and a value on the device's page, each with the count, the window and what they mean for new work, in neutral words.
   A client reads the code `start_failures` of an older hub as another reason.
   Two figures the page had before the one state, the devices low on capacity and the test VMs together, are the hub's `summary.capacity_low` and `summary.test_vms_total` (contracts/changes/FLEET-SUMMARY-TOTALS.md), counted beyond the bound of the list like the states, and lines of the tiles "Restricted" and "VMs in total", without a tile of their own.
3. **One load figure.**
   `load_use` is `{pct, binding, measured_at, fresh}` or null.
   `pct` is 100 less the stored free figure in percent, rounded up to a whole percent; `binding` names the resource that set it (`cpu`, `memory` or `disk`).
   A device that reports no disk has no free figure, so `load_use` is null; the hub never falls back to CPU and RAM alone.
   `load_use` is built only for the fleet (`scheduler/load.py`, `load_use_json`); the device lists of an organization keep `load.free` (`load_json`), read from the same stored measurement, so `pct` is `100 * (1 - load.free)` rounded up.
4. **Charts of the platform.**
   `GET /v1/platform/fleet/series?range=` answers per step the platform load weighted by cores, the count of devices and of devices with a figure, and the work carried in core-hours.
   The load is the sum of each device's mean use times its cores over the sum of those cores, taken over the devices with a figure and known cores.
   A device without a figure or without known cores is counted in `devices` and never makes the line null.
   Central hosts are left out of every figure, also one removed since, so the platform shows the runner devices alone.
   On the overview the charts stand open at load, by the owner's order of 2026-12-26 ("Here I miss the charts"): an exception to calm-page rule C6 (06-web.md section 12.3c), as on "My subscriptions".
   A person can close them; the address keeps that choice (`?charts=0`, `?charts=1` opens) and the padlock holds it.
   With the charts open the page kept calm-page rule C2 while they stood side by side; one below the other it is higher than C2 on the desktop, an accepted exception by [ADR-3757](3757-every-chart-fills-the-full-width.md) point 9 (section below).
   It shows two compact charts, the platform load and the work carried, one below the other at every width, each in the full width of the section, with plots 80 px high with their time axis (`OVERVIEW_HEIGHT`).
   Amended on 2026-12-28 (section below): until then they stood side by side from `lg` on.
   Their cards are compact and draw no legend: each chart has one line, whose name repeats the card's title, and the tooltip and the data table still name it.
   Below 861 px the phone measurements of the table below were taken with the small drawings beside their labels; since [ADR-3670](3670-every-chart-spans-its-card.md) each compact card draws its chart across its width, 64 px high, with its value range and newest value in one row above it and its time range below it, and the page keeps C2 on the phone with them, as ADR-3670 measures.
   The range switch stands on the line of the section's heading while the charts are open.
   The device counts of each step stand in the data table of the load chart, as columns without a line.
   The landing page shows the first five devices of the chosen order at every size, with "Show all" to every device.
   "Show all" takes the chosen search, state, kind and order along, so each filtered match is reached on the full list.
   The full list keeps the filter "needs attention" and the orders by hardware and by CPU, memory and disk use it had before, under their old address values; no row shows a column of them, and the landing page offers neither.
   So the landing page always links the full list: with fewer devices than rows it reads "Open the full list" in the place of "Show all" (Review 2 of #3035).
   Measured in the volume gate (`web/e2e/volume/calm.ts`, volume data and the app shell, desktop 1470 × 923, limit 1 385 px; phone 390 × 844, limit 2 532 px):

   | Tree | Desktop | Phone | Run |
   |---|---|---|---|
   | develop `32c791ac`, without charts, ten rows | 1 390 px, over C2 | 2 229 px | `tr-428f500dcffb` |
   | develop `99722cfa`, without charts, ten rows | 1 358 px | 2 229 px | `tr-d599b37ef9eb` |
   | this change before the compaction, charts open, ten rows | 1 572 px, over C2 | 2 369 px | `tr-428f500dcffb` |
   | this change, charts open, five rows, the volume hub without steps ("No data") | 1 292 px | 2 369 px | `tr-ec8c104a354f`, `tr-d599b37ef9eb` |
   | this change, drawn charts, plots 96 px, compact cards without legend, five rows | 1 356 px | 2 385 px | `tr-7958f8556d4a` |
   | this change, drawn charts, plots 80 px, compact cards without legend, five rows | 1 340 px | 2 385 px | `tr-8fd0cb603556` |

   Since Review 1 of `6daf47da` the volume data hold a day of fleet steps of 300 seconds for every device and the platform (`scripts/hub_test_volume.py`), and `web/e2e/volume/platform-fleet.spec.ts` measures only once both charts are drawn and asserts that none reads "No data".
   The page of one device measures 1 348 px on the desktop and 1 934 px on the phone with its charts closed as at load (C6); the test then opens them and asserts that its chart is drawn from the device steps (`tr-8fd0cb603556`).
   With the values of point 5 it measured 1 448 px on the desktop, above the 1 385 px of C2 (`tr-60469bf068e4`); its values now stand in five columns on a wide screen and the CPU of the load measurement in one line, and it measures 1 372 px on the desktop and 2 034 px on the phone (`tr-d0530a2c4cd3`).
   With the seven devices of the pictures of `design-acceptance/FLEET-PAGE` and drawn charts the page is 1 199 px high on the desktop without the app shell.
5. **Charts of a device.**
   `GET /v1/platform/fleet/{device}/series?range=` answers per step the device's CPU, RAM, disk and load in percent; disk is the share of its container that is not free for a new VM.
   On the device's page they stay in a disclosure closed by default (C6).
   The legend of its chart names its lines "Load", "CPU", "Memory" and "Disk" ("Auslastung", "CPU", "Arbeitsspeicher", "Speicherplatz"); the lower-case resource words stay for the hint "Bound by memory".
   Above the chart the page keeps what the page of a device showed before the one state, as values and not as a second state:
   - "Features differ" below the name, apart from the state (rule E-78);
   - CPU from the hub's load measurement (`load.cpu_pct`, "17% of the whole device" with "from its load measurement, 08:00" in the small line below) with the time of that measurement where the sample has no CPU, greyed with "(last report)" while `load.fresh` is false or the device is offline;
   - the free disk of the sample below the disk (`disk_free_bytes`, "90 GiB free");
   - the reachability of the sample: "Reachable", or "Unreachable" in red while current, each with the time of the sample, "Not known" without a sample, greyed with "(last report)" and no longer red once old.
   The state's reason `not_reachable` stays; the value only says what the newest sample reported.
6. **Background work.**
   A background job (`monitoring.fleet_steps`, every 300 seconds) writes the steps of 300, 1800, 7200 and 21600 seconds into `hub.fleet_device_step` and `hub.fleet_platform_step` from the load history and the rollups.
   A bounded back-fill reaches back one longest step per pass, at most 90 days, and never before the oldest measurement.
   A step adds up each measurement's load figure rounded up to a whole percent, as the device table rounds it, and averages those exactly; a steady 39.9 % free reads 61 % in the table and in the chart (Review 2 of #3035, point 5).
   Work that a 5-minute rollup takes in after its steps were computed reaches them: the rollup pass marks every longest step but the current one whose rollups of sessions and work VMs it wrote (`hub.fleet_work_mark`, migration `20261228004001_fleet_work_mark`), last in the transaction that writes them and prunes their raw samples.
   It records up to which cursor it marked (`metric_rollup_cursor.fleet_marked_through`, migration `20261228015409_fleet_marked_through`); a pass that finds it NULL or other than the cursor it locked follows a pass of the release before without marks and marks every longest step of the rollups' 90 days once more (Review 2 of #3583, point 1; Review 2 of #3610, hint).
   Each pass takes at most eight open marks: first those whose step reaches the retention edge within 24 hours, oldest first, then the others, newest first, so a mark near the edge is not taken in without its work while the marks of a gap are worked off (Review 2 of #3610, point 1).
   It recomputes the platform steps of each marked step it computed before that ends after the rollups' retention (Review 2 of #3583, point 3).
   It takes each mark in up to the count it read right before it moves its cursor, so a mark set again meanwhile stays open; the rest wait for the next passes and no mark is deleted (Review 2 of #3523, points 3 and 4).
   The cursor's column `received_through`, with which the passes before read the raw samples by `received_at`, is no longer used: the rollup pass could prune those samples in the transaction that took them in.
   Migration `20261227221157_fleet_step_late_and_redo` sets `redo_before`, so the pass recomputes the steps stored before with the rounded figure, one longest step per pass backwards; every step stays computed meanwhile and no row is deleted.
   The redo recomputes only the load and leaves the stored work of a step and the cores of its device steps of every length exactly as they are, also none (Review 2 of #3583, point 2); no pass replaces the work of a step whose rollups may be pruned in part, one that starts less than 300 s after the start of their retention (Review 2 of #3523, point 1).
   The requests only read stored steps; a step not yet computed is marked `computed: false` and is never computed in the request path.
   The steps are only inserted and updated, never deleted (E-66); the cursor `hub.fleet_step_cursor` is one row.
7. **Rights.**
   Both series need `platform:admin` and are audited as `read.platform.fleet_series` and `read.platform.fleet_device_series`.
   Every request and every statement stays within 100 ms.
   Measured by `tests/platform/hub/monitoring/test_fleet_series_timing.py` (test run `tr-20b049cb8c1f`, twice) on 50 devices with 92 days of stored steps (1,619,200 device steps, 32,384 platform steps), 156,000 load measurements and 8 days of 5-minute rollups (576,000 rows).
   The slowest of 20 requests per range took 5.6 ms for the platform's series and 5.7 ms for a device's, their slowest statements 1.3 ms and 3.9 ms; the slowest statement of one pass of the job with its back-fill step took 21.9 ms.
   The figures hold for this estate only; a larger one was not measured.

## Consequences

- A device the hub cannot judge fully still has one state, with every reason it found.
- The overview loses the columns CPU, RAM and disk; they move to the device's page.
- The chart of a range longer than the history shows steps that are not computed until the back-fill reached them.
- No feature switch: the change is on wherever it is deployed.

## Amendment of 2026-12-28

[ADR-3757](3757-every-chart-fills-the-full-width.md) forbids two charts side by side and requires every chart to fill the full width of its content area, at every width.

- Point 4: the charts of the platform load and of the work carried stand one below the other in the section "Load over time", each in the full width of the section, also from `lg` on.
- The figures of the table of point 4 were measured with the two charts side by side on the desktop.
  One below the other, the second chart's card adds 162 px on the desktop (154 px for the two cards side by side, 316 px one below the other, both measured in the measuring rig of #3758 at 1 470 × 923 with plots 80 px high); on the 1 340 px of `tr-8fd0cb603556` that is about 1 502 px, above the 1 385 px of C2.
  On the phone they stood one below the other before already, and the phone height is unchanged.
  C2 cannot be kept by other means: the charts stand open at load by the owner's order of 2026-12-26, the page already shows only five devices, and no spacing of the page saves 117 px.
  So `C2_ACCEPTED` of `web/e2e/volume/calm.ts` names `route:/platform/fleet` with ADR-3757 point 9; every other criterion still applies.

## Amendment of 2026-12-28: the pages show what is free

The pages of the fleet state what is still free, not how much is in use (contracts/changes/FLEET-FREE-CAPACITY.md).

- The overview opens with the free capacity of the whole platform as one large figure with a short bar, in the look of "Model availability", and beside it how many devices are usable.
- The figure is 100 less the platform's load of point 4, read from the newest computed 300-s step (`agent_hub.platform.fleet_series.newest_free`).
  It equals the last computed point of the chart in the ranges with 300-s steps (1h, 5h and the default 24h); the last point of 7d, 30d and 90d averages a longer step and may differ.
- The free percentages of the platform and of each device are stored with their step as the pages show them, and no request computes one ([E-101](../KONZEPT.md#e-101); Review 2 of #3811, point 1).
  Triggers of migration `20261228174450_fleet_step_free` write them with every row, so the steps a hub of the release before writes when it runs on this schema again have them too.
  The migration fills the stored steps the ranges can show (24 hours of 300-s steps, 7 days of 1800-s, 30 days of 7200-s and 90 days of 21600-s steps, each with six hours more), so the charts keep their whole history after the release (Review 1 of #3854, point 2).
  The hub is stopped while it migrates (ADR-1191 section 9), so no request waits for that update; it writes about 1,432 steps of the platform and of each device.
  Measured with 50 devices and 92 days of steps on 4 cores (`tr-8a6f6571d265`), it took 6 ms for 1,428 steps of the platform and 390 ms for 71,400 steps of the devices.
  The older steps, which no range shows, take theirs through the redo of point 6.
- `summary.usable` is the count of the newest build and is never counted in a request that reads the answer either.
  The stored count alone would contradict the rows after an operator's change ("10 of 9 devices usable" after a retirement), so the answer left it out until the next build (Review 2 of #3854).
  Since #4444 the change itself counts it again and stores it with the changed rows (`hub.fleet_answer.moved`, form 5 of the answer), so it stays in the answer.
- The figure of the platform always shows its one decimal place ("38.0% free"); a device's figure is a whole percent.
- The background build of the stored answer reads it, so no request gains a statement.
- The averages of the use in both series round a half up, as the database does for the free figures, no longer to the even digit: 28.25 % in use reads 28.3 instead of 28.2, and 71.7 % free (Review 2 of #3854).
- A step that ended more than 15 minutes before the build is no current measurement: the hub sends null and the page says so in words, never 0 % free.
- Whether a device is usable follows from its state alone, as every state on the page: `online`, or `restricted` by `capacity_low` alone, since a low capacity is a warning and closes no device.
  A device whose starts keep failing still counts: failed starts are no reason of a state (08-monitoring.md section 1.2), though the scheduler passes it over while another device can take the work.
- The one figure per device is its free share (`load_use.free_pct`), ordered with the least free first, which is the order of the highest load before; a device without a figure comes last.
- The meter warns from 20 % free down and is red at 0 %: the thresholds stay, read from the free side, and "Restricted" keeps its meaning.
  At 0 % the bar has nothing to fill, so the figure itself is red, as in "Model availability" and "GitHub quota", which share the look (Review 2 of #3811, point 3).
- The full list orders by the free share of CPU, memory or disk the device's page shows, the least free first, a device without one last (Review 2 of #3811, point 5).
- The charts of the platform and of one device draw the free shares, for one device also those of its CPU, memory and disk, so every percentage of a device and of the platform points the same way.
  The lines of the VMs on a device's page keep the memory in use of the VM, as the monitoring of VMs shows it.
- "Work carried" stays, since core hours are no share.
- The fields of the use stay in every answer for older clients, the new ones are optional.
- The stored answer has the form 3: a hub of the release before subtracts a changed device from every figure of a stored summary and fails on `usable`, so it must not read one (Review 2 of #3811, point 2).
  #3605 raised the form for its own fields, which covers this too; a hub reads its own form alone, since the index of a form 2 answer lacks the sections of the new parts.
- No feature switch: the change is on wherever it is deployed.
- The head figure adds 40 px to the overview on the desktop, which falls under the accepted exception of ADR-3757 point 9.
  On the phone the overview measures 2 508 px with it in the volume gate, within the 2 532 px of C2 (`tr-b39b1673dffc`, #4085); it was 2 520 px before the head figure and 2 538 px after #3854, over C2 (`tr-77b0a6638744`).
  There the figure, its bar and the space below them take 44 px, and the tiles stand 8 px apart instead of 16 px.
  The number of devices stands once on the card, in the line of the figure ("10 of 14 devices usable"); the first tile names it only while the hub sends no `usable`, which saves 24 px on the phone.
- The page of one device measures 1 372 px on the desktop, as before the head figure, within the 1 385 px of C2 (`tr-b39b1673dffc`, #4085); it was 1 456 px after #3854 (`tr-77b0a6638744`).
  Of the 84 px more, 16 px came from #3811: the source of the CPU of the load measurement wrapped in its column, so it reads "capacity measured 08:00" now and stays one line.
  The other 68 px came from #3605: the link "Search VMs" stood on a line of its own, and stands beside the filter of the VMs now.
