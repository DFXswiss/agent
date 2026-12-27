# DEVICE-CAPACITY – contract changes

`docs/platform/spec/08-monitoring.md` section 6.3, `docs/platform/spec/03-api.md` section 4.11 (additive).
Both routes read the stored samples and rollups (`hub.metric_sample`, `hub.metric_rollup`), the totals of ADR-477 (`hub.metric_total`) and the derived tables below.

## Storage (migrations `20261214200254_metric_rollup_2h` and `20261214230136_device_capacity_step`)

- New table `hub.metric_rollup_2h`: per device, session or work VM and two-hour bucket the sample-weighted sums of its 5-minute rollups (`docs/platform/spec/02-data-model.md` section 2.8).
- New table `hub.device_capacity_step`: per device and step of 300, 1800, 7200 or 21600 s its averaged CPU and memory, computed by the chart's own expression over its 5-minute rollups.
- New columns `hub.metric_rollup_cursor.coarse_before` and `steps_before` (`timestamptz` NULL): from where each table is complete.
- Both tables are derived from `hub.metric_rollup`; only the rollup pass writes them, for every bucket or step a received sample touches, and back-fills the history in bounded, restartable steps.
- No job deletes a row (rule E-66).
- The free capacity of `24h`, `7d`, `30d` and `90d` reads the device steps where they are complete, before that the two-hour rollups or the 5-minute rollups; a step gives the same figure from each.
- The runner usage reads the two-hour rollups for the whole two-hour buckets of every rolled-up range (`24h` and longer).

## Storage of the runner usage (migration `20261215032233_runner_usage`, follow-up of #1234)

- New table `hub.runner_usage_entity`: per session or work VM that measured CPU the session it counts for, that session's owner and workgroup, and its first and last measured 5-minute bucket.
  Its indexes: `runner_usage_entity_window` (`wg_id`, `last_at`) INCLUDE (`first_at`, `owner_id`, `entity_kind`), `runner_usage_entity_first` (`wg_id`, `first_at`) INCLUDE (`owner_id`, `entity_kind`) and `runner_usage_entity_session` (`session_id`).
- New table `hub.runner_usage_last`: per workgroup, UTC day, owner and kind how many entities of `runner_usage_entity` have their last measured bucket on that day (`integer`).
- New table `hub.runner_usage_2h`: per workgroup, two-hour bucket, owner and kind the sums of `metric_rollup_2h.cpu_core_seconds` (numeric) and `cpu_seconds` (bigint); index `runner_usage_2h_ts` (`ts`).
- New table `hub.runner_usage_day`: the same sums per workgroup, UTC day, owner and kind.
- New index `metric_rollup_2h_ts` on `hub.metric_rollup_2h (ts)` and new column `hub.metric_rollup_cursor.usage_before` (`timestamptz` NULL).
- The four tables are derived; only the rollup pass writes them and back-fills the history in bounded, restartable steps behind the two-hour rollups; no job deletes a row (rule E-66).
- `GET /v1/monitoring/runner-usage` reads them per person and bucket once the back-fill reached the window; the answer's shape is unchanged.

## Every membership of a device (migration `20261215074814_org_member_span`, follow-up of #1234)

- New projection table `hub.org_member_span`: per org, member and join (`joined_seq` integer) the entry that ended the membership (`removed_seq` integer NULL), with `kind`; primary key (`org_id`, `principal_id`, `joined_seq`).
- Written with `hub.org_member` by the projection of the membership log and rebuilt with it; the migration copies the newest membership of every member from `org_member`.
- The earlier memberships of a member that joined again before the migration are written by the one-time job `orgs.fill_member_spans` at the hub's start, before the first request (cursor table `hub.org_member_span_fill`); no person has to act.
  An org whose stored log does not verify is recorded (`pending`) and skipped, so the start goes on; it keeps the newest membership per member until the hourly pass fills it.
- `GET /v1/monitoring/capacity` counts a device in the steps of each of its memberships; the answer's shape is unchanged.

## `GET /v1/monitoring/capacity` and `GET /v1/monitoring/runner-usage` (new)

Two new endpoints behind the new feature switch `device_capacity_charts` (`src/agent_hub/features.json`, ADR-906 section 11): `api/monitoring-capacity.{request,response}.json` and `api/monitoring-runner-usage.{request,response}.json`, rows in `api/INDEX.json`, table `tests/platform/contracts/spec/endpoints-device-capacity.json`.
Their read-log actions are `read.monitoring.capacity` and `read.monitoring.runner_usage` (`enums/audit-actions.json`, `audit/read.monitoring.capacity.json`, `audit/read.monitoring.runner_usage.json`).
While the switch is off, the hub is built without both routes, which answer like any unknown path (`404 not_found`).
Every figure is the hub's (`agent_hub.monitoring.capacity`): the free percent of each device and of the organization per step, the number of available devices, and per person the measured CPU core-seconds with their parts, counts, mean cores and share.

## `GET /v1/monitoring/capacity`: `device_points` and the devices of their time (follow-up of #1234)

- New required boolean `device_points`: false when more devices are listed than the chart draws lines for (3, `agent_hub.monitoring.capacity.DEVICE_LINES`, the web's `DEVICE_LINES`); then every device's `points` is an empty list.
  The answer thus holds at most 3 x 360 device points beside the total instead of up to 10 000 x 360.
  The web reads `devices` and `devices_truncated` as before; an empty `points` parses as a device without points, and the chart drew no device line above 3 devices already, so the hub and the web may be updated in any order.
- `devices` names the devices that were devices of the organization in the window, also one retired or removed since.
  A device counts only in the steps that lie wholly within one of its memberships (the receipts of the log entries `joined_seq` and `removed_seq` of the new projection table `hub.org_member_span`, one row per membership) and start before it was retired, so a past step no longer changes when a device leaves or joins again.
- The newest steps of `24h` and longer, after the bucket the rollup pass reached, are read from the raw samples instead of answering null.

## `GET /v1/monitoring/capacity`: the total is the core-weighted average (order of 2026-12-16)

- `points` holds per step the average of the device-free values of the devices available in it, each weighted by its CPU cores, instead of their product; the shape of the answer is unchanged.
- Each device's own `points` and `available` are unchanged.
- The figure of every stored step changes with the hub's release, since the hub computes it at read time; no stored sample or rollup is rewritten.
- The web needs no change to read it; its texts name the new rule.

## `GET /v1/monitoring/capacity`: no central executor's host, `total_missing`

- The central executor's host is no device of this answer: a device whose runner announced `host.central_executor` or that any stored central certificate names (`hub.central_certificate`) is not in `devices`, not counted in `available` and not weighed in `points`, in no step, past or present, and it takes no place under the cap of `devices` (`devices_truncated`).
- The rule is the one of `GET /v1/platform/fleet` (`agent_hub.device.features.central_host_sql`), but it takes no state: a removed or retired host stays out of the past steps too.
- Before, such a host made every step null: it sends samples but reports no cores.
- Nothing stored changes: `hub.device_capacity_step`, `hub.metric_rollup` and `hub.metric_rollup_2h` hold one row per device and step or bucket, and the total is computed per request, so the past steps show the figure of the runner devices with the hub's release.
- New required field `total_missing`, null when every step with an available device has a total.
  Else an object: `steps`, the number of steps that have an available device but no total; `all`, true when no step of the window has a total; `devices` and `devices_total`.
  `devices` lists at most 10 devices without a figure in those steps (most steps first, then in the order of `devices`), each with `device_id`, `name_hint` (absent while none is known), `reason` and `steps`; `devices_total` is the number of such devices before the cut.
  `reason` is `no_cores` when the device's reported capacity names no positive number of cores, and `no_measurement` when it has cores but its samples of the step gave no CPU or memory share.
- A step in which an available device has no figure stays null, as before.
- `agent-platform monitoring --capacity` prints the field as it came and reads a missing one as null, so the hub and the clients may be updated in any order.

## `GET /v1/monitoring/runner-usage`: `pending` (repair of hub-call-inventory V15, then M32, since #1734 the violation V34)

- New required field `pending`, `{from, to}` or null: the span of the window that the rollup pass has not reached and that lies before the newest hour up to the hub's clock (`agent_hub.monitoring.capacity.RAW_SPAN`; a window of `30d` or `90d` ends hours after the clock).
  The hub reads the raw samples for that newest hour only, so a request stays within 100 ms while the pass lags; the use of the pending span is in no figure of the answer.
- null when every part of the window is counted, which is the case whenever the rollup pass is less than an hour behind.
- The web and `agent-platform monitoring --runner-usage` read a missing field as null, so the hub and the clients may be updated in any order.

## `GET /v1/config`: `features.device_capacity_charts` (additive)

`api/config.response.json` gets the optional boolean `features.device_capacity_charts`.
An older hub sends no such key, which every client reads as off, so the hub and the clients may be updated in any order.

## `enums/ui-views.json`: `monitoring.runners` (additive)

The view type `monitoring.runners` (`/o/:org/monitoring/runner-usage`), listed after `monitoring.unassigned`, so the UI health report names the full list of "Who used how much" instead of counting it as `other`; the hub's copy (`agent_hub.telemetry.views`) carries it.
A hub that does not know the type yet counts reports of `monitoring.runners` as `other`, as the file says.
