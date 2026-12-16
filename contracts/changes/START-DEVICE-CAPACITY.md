# START-DEVICE-CAPACITY – contract changes

[ADR-1291](../../docs/platform/adr/1291-device-capacity-on-the-start-page.md), `docs/platform/spec/08-monitoring.md` section 6.3a, `docs/platform/spec/03-api.md` section 4.11 (additive).
The start page shows the chart "Net free over time" of the devices below the one of the subscriptions, and below it two hourly bar charts of the used device capacity, per person and per kind; the monitoring page shows the two hourly charts as well.

## Storage (migration `20261215132200_runner_usage_hour`)

- New table `hub.ci_vm`: every work VM the hub knows to be a CI VM (`vm_id` text NOT NULL; `session_id` uuid NOT NULL, the session that bore it; `recorded_at` timestamptz NOT NULL, default `now()`), primary key (`vm_id`, `session_id`); indexes `ci_vm_session` (`session_id`) and `ci_vm_recorded` (`recorded_at`).
  A later CI VM of another session that drew the random ID of an earlier one is a row of its own.
  Each rollup pass adds the VMs and sessions `hub.reservation_counter` holds with `vm_kind` `ci` that it does not know yet; the migration adds every such pair at once (`recorded_at` the epoch).
  The handler of `runtime` is unchanged.
  The export of an organization takes the rows of its sessions.
- New partial index `reservation_counter_ci` on `hub.reservation_counter (vm_id) INCLUDE (session_id) WHERE vm_kind = 'ci'`, by which the pass reads the CI VMs.
- New table `hub.runner_usage_hour`: per workgroup, UTC hour, owner and kind (`session`, `workvm`, `ci`) the core-seconds of the 5-minute rollups of its sessions and work VMs (`numeric`); indexes `runner_usage_hour_ts` (`ts`) and `runner_usage_hour_owner` (`owner_id`, `wg_id`, `ts`) INCLUDE (`core_seconds`).
- New table `hub.runner_usage_hour_kind`: its sums per workgroup, UTC hour and kind (`numeric`); primary key (`wg_id`, `ts`, `kind`).
- New table `hub.runner_usage_person_day`: its sums per workgroup, UTC day and person (`numeric`); primary key (`wg_id`, `day`, `owner_id`).
- New column `hub.metric_rollup_cursor.hours_before` (`timestamptz` NULL): from where the three tables are complete.
- The three tables are derived: only the rollup pass writes them, for every hour a received sample or a newly recorded CI VM touches, and back-fills the history in bounded, restartable steps behind `runner_usage_entity`.
  A key that an hour no longer holds keeps its row with 0; no job deletes a row (rule E-66).
- Nothing of the storage is behind the feature switch: it only adds rows, and a period switched on later must already have its history.

## `GET /v1/monitoring/runner-hours` (new)

A new endpoint behind the new feature switch `start_device_capacity` (`src/agent_hub/features.json`, ADR-906 section 11): `api/monitoring-runner-hours.{request,response}.json`, a row in `api/INDEX.json`, table `tests/platform/contracts/spec/endpoints-start-device-capacity.json`.
Its read-log action is `read.monitoring.runner_hours` (`enums/audit-actions.json`, `audit/read.monitoring.runner_hours.json`).
While the switch is off, the hub is built without the route, which answers like any unknown path (`404 not_found`).
It takes `org` and `range` as `GET /v1/monitoring/runner-usage` does and answers per UTC hour of the range's window the measured core-seconds of everybody, the people of the bars (every person while at most four used capacity, else the first three and `people_rest`, with `people_count`) and one line per kind; every figure is the hub's (`agent_hub.monitoring.runner_hours`).
An hour before the bound the back-fill reached (`complete_from`), and an hour not begun by the hub clock (the end of a `30d` or `90d` window), has no figure (null), never 0.

## `GET /v1/config`: `features.start_device_capacity` (additive)

`api/config.response.json` gets the optional boolean `features.start_device_capacity`; fixtures `valid/features-start-device-capacity.json` and `invalid/features-start-device-capacity-not-boolean.json`.
An older hub sends no such key, which every client reads as off, so the hub and the clients may be updated in any order.
