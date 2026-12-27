# FLEET-STATE – one state and one load figure per device, and the charts of the platform

Additive change (ADR-027 section 3).
03-api.md section 4.11, 08-monitoring.md section 6.2, ADR-3035.

- `api/platform-fleet.response.json`: every device carries the optional `status`, exactly one state of `offline`, `paused`, `restricted` and `online` with every reason that applies (`$defs/device_status`, `$defs/status_reason`).
- The hub computes the state by the precedence offline > paused > restricted > online (`agent_hub.platform.fleet_state.status_of`).
- A device is restricted while it is online and not paused but capacity_low, below the minimum runner version, out of the placement for its start failures, not in the device state `active`, or not reachable by its newest sample.
- The reasons name everything that applies, also what a state of higher precedence hides, in the order of that precedence; `since` is present where the hub knows it (the last contact, the pause, the newest sample).
- `summary.states` counts the devices per state, so online, paused, restricted and offline always add up to `summary.devices`, also in an answer that cuts a list.
- `online`, `pause`, `summary.online` and `summary.paused` stay as they are for older clients.
- Every device carries the optional `load_use`: `pct` is 100 less the free figure the hub stored with the newest load measurement (`load.free`, ADR-2020 D-2020-15), rounded up to a whole percent, with the resource that binds it (`binding`), `measured_at` and `fresh` of that measurement (`agent_hub.scheduler.load.load_use_json`).
- `load_use` is null while the device never reported a measurement or its newest measurement has no free figure: a device that reports no disk figures or no container size has none, and the hub never falls back to the CPU and memory alone.
- The device lists of an organization serve the same figure as `load.free`: `load_use.pct` is `100 * (1 - load.free)` rounded up.
- New `GET /v1/platform/fleet/series?range=` (`api/platform-fleet-series.*`, right `platform:admin`, read resource `platform.fleet_series`): per step of the range the load figure of the platform weighted by CPU cores over the measured runner devices, how many devices reported a measurement and how many had a figure, their cores, and the CPU core-hours the sessions and work VMs measured.
- New `GET /v1/platform/fleet/{device}/series?range=` (`api/platform-fleet-device-series.*`, right `platform:admin`, read resource `platform.fleet_device_series`): per step the CPU, memory and disk use and the load figure of one runner device from its load measurements.
- Both read only the steps the hub's background pass stores (`hub.fleet_device_step`, `hub.fleet_platform_step`, migration `20261226213000_fleet_steps`).
- A step is `computed: true` when it starts before `computed_through` and not before the oldest step the pass's back-fill reached; any other step is `computed: false`, with null figures and 0 counts, also one before the oldest measurement or the rollups' 90 days, where the back-fill stops.
- The ranges are those of the capacity charts (`1h`, `5h`, `24h`, `7d`, `30d`, `90d`); the central executors' hosts, also one removed since, are no devices of either series.
- `audit/read.platform.fleet_series.json`, `audit/read.platform.fleet_device_series.json`, `enums/audit-actions.json`: the two read actions.
- `api/org-devices.response.json` and `api/platform-fleet.response.json` (`devices[]`): `host_name` only on a platform device, as DEVICE-HOST-NAME.md (ADR-3033) says; an `anyOf` of the device names the two cases, a platform device or a device without `host_name`, so an organization's own device with `host_name` is invalid (fixtures `invalid/host-name-of-an-org-device.json`).
  The hub already sends it so; nothing changes for a client.
- Operational data only: states, reason codes, times, percentages and counts.
