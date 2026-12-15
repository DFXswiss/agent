# START-DEVICE-CAPACITY – contract changes

[ADR-1291](../../docs/platform/adr/1291-device-capacity-on-the-start-page.md), `docs/platform/spec/08-monitoring.md` section 6.3a, `docs/platform/spec/03-api.md` section 4.11 (additive).
The start page shows the chart "Net free over time" of the devices below the one of the subscriptions, and below it two hourly bar charts of the used device capacity, per person and per kind; the monitoring page shows the two hourly charts as well.

## Storage (migration `20261215132200_runner_usage_hour`)

- New table `hub.ci_vm`: every work VM the hub knows to be a CI VM (`vm_id` text, primary key; `session_id` uuid NULL, the session that bore it; `seen_at` timestamptz NULL, the start of its first `runtime` item); index `ci_vm_session` (`session_id`).
  The handler of `runtime` adds a VM at its first item with `vm_kind` `ci`; the migration adds every VM `hub.reservation_counter` holds with `vm_kind` `ci` (`seen_at` NULL).
  The export of an organization takes the rows of its sessions.
- New table `hub.runner_usage_hour`: per workgroup, UTC hour, owner and kind (`session`, `workvm`, `ci`) the core-seconds of the 5-minute rollups of its sessions and work VMs (`numeric`); index `runner_usage_hour_ts` (`ts`).
- New column `hub.metric_rollup_cursor.hours_before` (`timestamptz` NULL): from where `runner_usage_hour` is complete.
- The table is derived: only the rollup pass writes it, for every hour a received sample touches, and back-fills the history in bounded, restartable steps behind `runner_usage_entity`.
  A key that an hour no longer holds keeps its row with 0; no job deletes a row (rule E-66).
- Nothing of the storage is behind the feature switch: it only adds rows, and a period switched on later must already have its history.

## `GET /v1/monitoring/runner-hours` (new)

A new endpoint behind the new feature switch `start_device_capacity` (`src/agent_hub/features.json`, ADR-906 section 11): `api/monitoring-runner-hours.{request,response}.json`, a row in `api/INDEX.json`, table `tests/platform/contracts/spec/endpoints-start-device-capacity.json`.
Its read-log action is `read.monitoring.runner_hours` (`enums/audit-actions.json`, `audit/read.monitoring.runner_hours.json`).
While the switch is off, the hub is built without the route, which answers like any unknown path (`404 not_found`).
It takes `org` and `range` as `GET /v1/monitoring/runner-usage` does and answers per UTC hour of the range's window the measured core-seconds of everybody, one line per person (at most four parts per bar: the first three and `people_rest`) and one line per kind; every figure is the hub's (`agent_hub.monitoring.runner_hours`).

## `GET /v1/config`: `features.start_device_capacity` (additive)

`api/config.response.json` gets the optional boolean `features.start_device_capacity`; fixtures `valid/features-start-device-capacity.json` and `invalid/features-start-device-capacity-not-boolean.json`.
An older hub sends no such key, which every client reads as off, so the hub and the clients may be updated in any order.
