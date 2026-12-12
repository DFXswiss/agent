# M6-FIGURES – the hub serves the capacity, monitoring and fleet figures

Owner's decision of 2026-12-04 ("Kann nicht sein, dass irgendwas im Frontend berechnet wird, was ins Backend
gehört."): a figure is computed once, by the hub, and served; the web client and the agent tool show it.
Additive for
the device lists and the overview's lists; the overview, the fleet and the series answer gain required fields, and the
web client and the agent tool refuse an answer without them (the old form, see the invalid fixtures below).

- Every device row of every device list (`org-devices.response`, `workgroup-get.response` `device_ref`,
  `workgroup-device-candidates.response`, `monitoring-overview.response`, `platform-fleet.response`) gains the hub's
  figures of its capacity (`agent_hub.scheduler.core.Capacity.fields`, the scheduler's own rule): `memory_use`,
  `cpu_use` and `session_limit` (`api/objects.json#/$defs/…`), next to the reasons of CAPACITY-STATE
  (`capacity_reasons`, `common.json#/$defs/capacity_reasons`), which every row now carries; `memory_use.short` is true
  exactly when those reasons name the really free memory or an older runner's VM slots.
- `api/objects.json#/$defs/metric_sample` gains `net_rx_rate`/`net_tx_rate` (`byte_rate`): the bytes per second since
  the entity's sample before, computed when the hub reads a sample (overview, fleet, SSE `metrics` frames), never
  stored, so a sample stored before this change gets them as well.
  The outbox `metric_sample` a runner reports is
  unchanged (the rates are not reported).
  Likewise it gains `mem_share`, `disk_share` and `guest_mem_available_share`
  (`fit_share`: used over present, null without both, without a positive present value or when the used value
  exceeds it; `agent_hub.monitoring.read.share`, which the fleet's `cpu_share` uses as well) and `stale_at` (`ts`
  plus 60 s, `agent_hub.monitoring.read.stale_at`: the web greys a value once its clock is past it, without a 60 s
  rule of its own).
- The VM start queue the hub keeps per device (`agent_hub.monitoring.vm_queue.queues`) gains `stale_at` as well.
- `monitoring-overview.response`: each session gains `vm_id` (the VM its row names) and `context_share` (the share of
  the context window its newest request used, `agent_hub.monitoring.read.context_share`); the answer gains `summary`
  `{capacity_low, memory_alarms, unassigned}`, counted over everything the member sees and before the session cap.
  The web client no longer reads `GET /v1/sessions/{id}` per session to find its VM.
- `monitoring-series.request`: `range` (`15m`, `1h`, `6h`, `24h`, `7d`, `30d`, `90d`) instead of `from`/`to`/`step`
  (still accepted, all three together and never with `range`: a `oneOf` of the two forms), and the metrics
  `net_rx_rate`/`net_tx_rate`;
  `monitoring-series.response` gains `from`, `to`, `step`, `rollup`.
- `platform-fleet.response`: each VM gains `group` and `memory_share` (its host footprint over its configured RAM,
  `agent_hub.platform.fleet.memory_share`), each device `cpu_share` and `group_counts`, the answer `summary`
  `{devices, online, vms, memory_alarms}`, counted over the whole platform before any cap.
- Shared fixtures that the hub tests produce, the web tests render and the agent tool tests print:
  `api/org-devices.response/valid/capacity-figures.json`, `api/monitoring-overview.response/valid/figures.json`,
  `api/platform-fleet.response/valid/figures.json`, `api/monitoring-series.response/valid/range.json`.
- The old forms are refused: `org-devices.response/invalid/without-capacity-figures.json` (an unknown reason:
  CAPACITY-STATE's `capacity-reason-unknown.json`), a device row without the capacity figures in every other device list
  (`invalid/device-without-capacity-figures.json` of `monitoring-overview.response`, `platform-fleet.response`,
  `workgroup-get.response` and `workgroup-device-candidates.response`),
  `monitoring-overview.response/invalid/without-summary.json`, `session-without-vm.json` and
  `sample-without-rates.json`, `platform-fleet.response/invalid/without-groups-and-summary.json`,
  `monitoring-series.response/invalid/without-window.json`, `monitoring-series.request/invalid/range-unknown.json`,
  `without-range-or-window.json`, `range-with-window.json` and `from-without-to-and-step.json` (neither form, both
  forms, an incomplete window), `ws/sse/metrics/invalid/sample-without-rates.json`; a sample without the shares or
  `stale_at` (`monitoring-overview.response/invalid/sample-without-shares.json`,
  `ws/sse/metrics/invalid/sample-without-shares.json`), a session without `context_share`
  (`monitoring-overview.response/invalid/session-without-context-share.json`) and a fleet VM without `memory_share`
  (`platform-fleet.response/invalid/vm-without-memory-share.json`).
- The cost of a session stays `usage.cost_micro_usd`; the web shows it in USD (a unit conversion of the hub's value,
  presentation only).

Roll-out: hub first, then the web client and the agent tool (they need the new fields).
Runners are not touched.

**Amended by [E-71.md](E-71.md) (ADR-819, 2026-12-08).**
Of the figures of a device row `cpu_use` is removed; every
device row carries `load` instead (the device's load score with the CPU use and the RAM use it was computed from, the
hub's time of the measurement and whether it is fresh; null for a device that never reported a measurement).
A row
that still carries `cpu_use` is refused (`org-devices.response/invalid/cpu-use-removed.json`).
