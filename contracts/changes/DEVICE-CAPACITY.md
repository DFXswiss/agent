# DEVICE-CAPACITY – contract changes

`docs/platform/spec/08-monitoring.md` section 6.3, `docs/platform/spec/03-api.md` section 4.11 (additive).
Both routes read the stored samples and rollups (`hub.metric_sample`, `hub.metric_rollup`), the totals of ADR-477 (`hub.metric_total`) and the two-hour rollups below.

## Storage (migration `20261214200254_metric_rollup_2h`)

- New table `hub.metric_rollup_2h`: per device, session or work VM and two-hour bucket the sample-weighted sums of its 5-minute rollups (`docs/platform/spec/02-data-model.md` section 2.8).
- New column `hub.metric_rollup_cursor.coarse_before` (`timestamptz` NULL): from where the two-hour rows are complete.
- The rows are derived from `hub.metric_rollup`; only the rollup pass writes them, for every two-hour bucket a received sample touches, and back-fills the history in bounded, restartable steps.
- No job deletes a row (rule E-66).
- The free capacity of `30d` and `90d` reads them; the runner usage reads them for the whole two-hour buckets of every rolled-up range (`24h` and longer).

## `GET /v1/monitoring/capacity` and `GET /v1/monitoring/runner-usage` (new)

Two new endpoints behind the new feature switch `device_capacity_charts` (`src/agent_hub/features.json`, ADR-906 section 11): `api/monitoring-capacity.{request,response}.json` and `api/monitoring-runner-usage.{request,response}.json`, rows in `api/INDEX.json`, table `tests/platform/contracts/spec/endpoints-device-capacity.json`.
Their read-log actions are `read.monitoring.capacity` and `read.monitoring.runner_usage` (`enums/audit-actions.json`, `audit/read.monitoring.capacity.json`, `audit/read.monitoring.runner_usage.json`).
While the switch is off, the hub is built without both routes, which answer like any unknown path (`404 not_found`).
Every figure is the hub's (`agent_hub.monitoring.capacity`): the free percent of each device and of the organization per step, the number of available devices, and per person the measured CPU core-seconds with their parts, counts, mean cores and share.

## `GET /v1/config`: `features.device_capacity_charts` (additive)

`api/config.response.json` gets the optional boolean `features.device_capacity_charts`.
An older hub sends no such key, which every client reads as off, so the hub and the clients may be updated in any order.
