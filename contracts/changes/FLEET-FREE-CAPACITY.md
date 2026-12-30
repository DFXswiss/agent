# FLEET-FREE-CAPACITY – the fleet page shows what is free, not what is in use

Additive change (ADR-027 section 3).
03-api.md section 4.11, 06-web.md section 7.6, 08-monitoring.md section 6.2, ADR-3035 (amendment).

- `api/platform-fleet.response.json`: the optional `free` is the free capacity of the whole platform now: `pct` with one decimal place, the start `ts` of its step, the `devices` that reported in it, those `measured` and their `cores`.
- `free` is the newest computed 300-s step of `GET /v1/platform/fleet/series`, so it is the last computed point of the page's chart in the ranges with 300-s steps, `1h`, `5h` and `24h` (`agent_hub.platform.fleet_series.newest_free`).
  The last point of `7d`, `30d` and `90d` averages a longer step and may differ.
- `free.pct` is null while no device was measured in that step; `free` is null while no step is computed or the newest one ended more than 15 minutes before the answer was built.
- The hub reads `free` in the background build of the stored answer, never in a request; `part=summary` and `limit` carry it as well.
- The optional `summary.usable` counts the devices usable by their state alone: `online`, or `restricted` by `capacity_low` alone, which is a warning (`agent_hub.platform.fleet_state.usable`).
  A device whose starts keep failing still counts, since failed starts are no reason of a state.
  The newest build counts it, and the hub counts it again when an operator pauses, retires or changes a device; no request that reads the answer does (KONZEPT E-101).
  A hub before the form 5 of the stored answer leaves it out between such a change and its next build.
- `devices[].load_use` gains the optional `free_pct`, 100 less `pct`.
- `devices[]` gains the optional `free_shares` with the free parts 0 to 1 of `cpu`, `memory` and `disk`, each 1 less the share of the use the row carries.
- `api/platform-fleet-series.response.json`: every point gains the optional `free_pct`, 100 less `load_pct`.
- `api/platform-fleet-device-series.response.json`: every point gains the optional `free_pct`, `free_cpu_pct`, `free_memory_pct` and `free_disk_pct`, 100 less `load_pct`, `cpu_pct`, `memory_pct` and `disk_pct`.
- The free figures of both series are stored with their step and a request only reads them (KONZEPT E-101, hub migration `20261228174450_fleet_step_free`).
- The rounding of the figures of the use in both series changes at a tie: `load_pct`, `cpu_pct`, `memory_pct` and `disk_pct` now round a half up, where they took it to the even digit before.
  So 28.25 % in use reads 28.3, not 28.2, and its free counterpart 71.7: the two add up to 100, since the database rounds the use the same way before it takes it from 100.
- Every free figure is null while its figure of the use is null; every figure of the use stays for older clients.
  The migration fills them in every stored step a range can show, so the charts keep their whole history; the older steps, which no range shows, take theirs from the background pass.
- The stored answer has the form 3 (`fleet_store.FORM`, entered with LISTS-ADMIN): a hub of a release before it reads the form 2 only, so it never meets a summary with `usable`, from which it cannot subtract a changed device.
  This release reads no answer of the form 2 either: until its start build ends, a reader gets `503 unavailable` with `Retry-After: 1`.
- Operational data only: percentages, counts and a time.
