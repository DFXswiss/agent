# VM-SLOTS – a device's room is its RAM, CPU and disk: the counters of VM slots leave

There is no fixed number of VMs on a device.
A runner computed one from the VM memory budget and the default VM size, and views, metrics and reports showed it as places that are taken or free.
ADR-2928 already took it out of the decisions; this change takes the figures themselves out.

## Added

- `common.json#/$defs/capacity_reasons`: the value `unreported` - the runner reports no `memory_free_mib`, so nobody can say how much room the device has.
  `capacity_low` is true with it and `memory_use.short` is false: a missing report is no measured shortage.
  It decides nothing.

## Removed

- `common.json#/$defs/capacity`: `vm_slots_total` and `vm_slots_free` are no longer required, and a runner no longer sends them, `sessions_per_vm` or `vms_max` in its heartbeat (`agent_runner.vm.capacity`).
  The hub neither stores nor serves nor reads them.
  An API answer refers to the new `$defs/capacity_served`, which is `$defs/capacity` without these four keys.
  `pool_ready` stays: it counts the warm VMs that are ready, not a capacity.
- `common.json#/$defs/capacity_reasons`: the value `slots` (the list is `memory`, `promised`, `queued`, `unreported`).
- `api/objects.json#/$defs/session_limit` and `session_limit` of every device row of the API (`org-devices`, `workgroup-get`, `workgroup-device-candidates`, `monitoring-overview`, `platform-fleet`).
- `free_vm_slots` of a sample in the API and the live frames (`api/objects.json`), of the metrics a series can be asked for (`monitoring-series`, `device-workgroup-metrics`) and of the tool `get_metrics` (`mcp/objects.json`), which never offered a device, the only entity that had the figure.
- The runner's gauges `agent_runner_device_vm_slots` and `agent_runner_device_vm_slots_free` (`docs/platform/spec/08-monitoring.md` section 3).

## The remaining old forms (roll-out step 1)

A heartbeat: the hub's check closes a connection with an unknown capacity counter (1008), and an older runner still sends the four counters.
They stay in `$defs/capacity` as tolerated counters of a heartbeat: the hub accepts them, checks them as counters and drops them (`agent_hub.stream.ws` `DROPPED_CAPACITY_KEYS`).
The fixture `ws/device/heartbeat/valid/vm-slots-removed` is that form.

A metric sample: an older runner's queue still holds samples with `free_vm_slots`, and an outbox item that is refused is lost.
The key is optional in `outbox/objects.json`, checked and dropped.
The fixture `outbox/metrics/valid/free-vm-slots-removed` is that form.

The signed enrolment: the body of `POST /v1/device/enroll` and the entry `device_certify` of the platform log are signed with the capacity in them, and every stored entry must verify for ever.
The verifiers of the hub, the runner and the web accept exactly two forms: the former one with five counters and the new one with three (`vm_memory_budget_mib`, `vm_memory_used_mib`, `pool_ready`).
The schema of both is the new `common.json#/$defs/capacity_signed`.
A form with only one of the two counters is refused: the enrolment with `request_invalid`, a log entry by every verifier with `header_invalid`.
A runner still writes the former form, with 0 for both counters (`agent_runner.decisions.UNKNOWN_SLOTS`): an older runner and a web client that is still open refuse the new form, and with it the whole log.
The hub reads neither counter and stores the capacity without them, from an enrolment and from a certification alike; the replay of an enrolment compares the request as it was sent.

The guard for mixed versions: a runner of this change announces the feature `log.capacity` (`Agent-Features`).
With it a fully configured central executor announces 61 tokens, one more than the former bound of 60.
This hub keeps up to 64 (`agent_hub.device.features.MAX_FEATURES`), and `devices[].features` of `api/me-devices.response.json` takes 64 (`maxItems`, before 60), which leaves room for three further tokens.
The difference of a device's features (`common.json#/$defs/device_feature_difference`) follows: `extra` takes 64 (before 60) and `missing` twice the bound, 128 (before 120).
A hub of the bound of 60 cuts only `wait.self_pull` of such a device and sends it every hint until it is updated.
`POST /v1/platform/log` refuses a new `device_certify` with three counters (`409 peer_outdated`, `detail.devices`) while an active device, of the platform or of an organization, has not announced it.
An older runner would stop at the entry and miss every later decertification.
The former form is appended as before, and entries already stored are never judged again.
The guard judges the devices that are active at the append, as every guard of the platform log does (`log.policy`, ADR-079).
A runner from before this change that is set up after such an entry verifies no platform log: it stops at that entry and stays without work until it is updated.
No entry of the new form exists before step 2, and step 2 names what must hold first.

Step 2, in later changes:

- Once every active device announces `log.capacity` and the setup of a new device installs a runner that announces it, a runner writes the new form and `UNKNOWN_SLOTS` goes; the verifiers keep reading the former form.
  An inactive device from before this change is updated before it is activated again.
  The raise `runner_raises/PR-3088.json` of this change gives such a runner a version of its own, so the device list shows it; the minimum of the hub stays.
- Once no runner before this change is connected, the four counters leave the hub's accepted set and `free_vm_slots` leaves `outbox/objects.json`; the two fixtures above move to the invalid ones.
- The columns `free_vm_slots` of `hub.metric_sample` and `free_vm_slots_avg` and `free_vm_slots_max` of `hub.metric_rollup`, with those of their archives, are neither written nor read any more.
  Dropping them deletes stored history, which needs a decision of its own (rule E-66), and it must not run while a hub that still writes them serves.

## Old data

A stored `device.capacity` and a kept history version may still hold the four counters: the hub reads the capacity without them (`Capacity.of`), and the device's next heartbeat replaces it.
`storage/classes.py` still recognises a kept version that differs only in `vm_slots_free`.

## Vectors

`enroll.json` and `platform-log.json` gain the form with three counters (`three_counters`), and `platform-log.json` two entries with only one of the two counters, which every verifier refuses.
No signed byte of an existing vector changes.

## Fixtures

- `ws/device/heartbeat`: every fixture loses the counters; new valid `vm-slots-removed` (the tolerated form).
- `outbox/metrics`, `outbox/item`: every fixture loses `free_vm_slots`; new valid `free-vm-slots-removed`.
- `api/device-enroll.request`, `log/platform/device_certify`: new valid `three-counters`, new invalid `capacity-with-vm-slots-total-only` and `capacity-with-vm-slots-free-only`; the others keep the former form.
- `api/platform-enrollments.response`: new invalid `capacity-with-one-former-counter`.
- `api/org-devices.response`, `api/platform-fleet.response`, `api/monitoring-overview.response`, `api/workgroup-device-candidates.response`: new invalid `capacity-slots-removed` and `capacity-limits-removed`.
- `api/org-devices.response`: new invalid `session-limit-removed` and `capacity-reason-slots-removed`; `capacity-figures` names `unreported` for the runner without a report.
- Every fixture of the five device lists and of the samples loses the figures.

## Roll-out

Hub and web first (released together), then the runners.
A runner of this change against an older hub would be closed for the missing counters, and its samples refused, so the hub goes first, and it is not rolled back below this change while such a runner is connected.
A browser tab that was opened before the release drops the device rows and live samples that lack the removed keys until it is reloaded, as with E-71.
An older runner stays connected and keeps its place in the scheduling: the hub judged it by RAM, CPU and disk before this change already.
